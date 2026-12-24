from __future__ import annotations

import asyncio
import math
import mimetypes
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from backend.ai_engine import (
    get_ai_quota_status,
    invoke_ai_analysis,
    invoke_external_llm,
    record_ai_quota_usage,
    reset_ai_quota,
    send_webhook_alert,
    test_ai_connection,
    test_ai_quota_allowance,
)
from backend.b3_importer import parse_b3_file
from backend.market_data import (
    get_bcb_selic,
    get_stock_deep_dive,
    sync_all_market_data,
    test_market_data_quality,
)
from backend.portfolio_engine import (
    _is_duplicate_dividend,
    build_portfolio_ai_prompt,
    compute_holdings_from_ledger,
    compute_portfolio_dashboard,
    compute_rebalancing,
    compute_upcoming_dividends,
    export_portfolio_csv,
    get_active_portfolio_tickers,
    get_brapi_multi_catalog,
    get_fii_catalog,
    get_upcoming_dividends_catalog,
    search_assets,
    sync_portfolio_dividends_from_yahoo,
)
from backend.public_intel import get_stock_public_intel
from backend.storage import (
    ensure_directory,
    get_default_user_state,
    load_config,
    mask_api_key,
    read_json_file,
    save_config,
    write_json_file,
    write_server_log,
)
from backend.valuation import export_ranking_csv, parse_pt_number
from backend.vault import (
    VaultLockedError,
    get_vault_status,
    lock_vault,
    read_vault,
    set_vault_password,
    unlock_vault,
    write_vault,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ensure_directory(ROOT_DIR / "data")
PUBLIC_DIR = ensure_directory(ROOT_DIR / "public")
CACHE_PATH = DATA_DIR / "stocks_cache.json"
USER_STATE_PATH = DATA_DIR / "user_state.json"

if not USER_STATE_PATH.exists():
    write_json_file(USER_STATE_PATH, get_default_user_state())

app = FastAPI(title="ValuationIA • B3 API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def no_store_headers(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception as exc:
        write_server_log(ROOT_DIR, f"HTTP 500 ({request.url.path}): {exc}")
        return JSONResponse(status_code=500, content={"error": str(exc)})
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/health")
async def api_health() -> dict[str, Any]:
    cache = read_json_file(CACHE_PATH)
    selic = cache.get("selic") if isinstance(cache, dict) and cache.get("selic") else (await get_bcb_selic())["rate"]
    return {
        "ok": True,
        "backend": "python-fastapi",
        "selic": selic,
        "cachedCount": int(cache.get("count") or 0) if isinstance(cache, dict) else 0,
        "updatedAt": cache.get("updatedAt") if isinstance(cache, dict) else None,
    }


@app.get("/api/stocks")
async def api_stocks() -> dict[str, Any]:
    cache = None
    if CACHE_PATH.exists():
        age_hours = (time.time() - CACHE_PATH.stat().st_mtime) / 3600.0
        if age_hours < 24.0:
            cache = read_json_file(CACHE_PATH)
    if not isinstance(cache, dict) or not cache.get("stocks"):
        cache = await sync_all_market_data(ROOT_DIR)
    return cache


@app.post("/api/sync")
async def api_sync() -> dict[str, Any]:
    return await sync_all_market_data(ROOT_DIR)


@app.get("/api/validate")
async def api_validate(live: str = "0") -> dict[str, Any]:
    return await test_market_data_quality(ROOT_DIR, include_live=(live == "1"))


@app.get("/api/stock")
async def api_stock(ticker: str = "") -> dict[str, Any]:
    if not ticker or not ticker.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'ticker' obrigatório.")
    tk = ticker.strip().upper()
    cache = read_json_file(CACHE_PATH)
    base = None
    if isinstance(cache, dict):
        for s in cache.get("stocks") or []:
            if s.get("ticker") == tk:
                base = s
                break
    deep = await get_stock_deep_dive(ROOT_DIR, tk)
    return {"ticker": tk, "base": base, "deepDive": deep}


@app.get("/api/intel")
async def api_intel(ticker: str = "", refresh: str = "0") -> dict[str, Any]:
    if not ticker or not ticker.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'ticker' obrigatório.")
    tk = ticker.strip().upper()
    company_name = ""
    cache = read_json_file(CACHE_PATH)
    if isinstance(cache, dict):
        for s in cache.get("stocks") or []:
            if s.get("ticker") == tk and s.get("companyName"):
                company_name = str(s["companyName"])
                break
    return await get_stock_public_intel(
        root_dir=ROOT_DIR,
        ticker=tk,
        company_name=company_name,
        include_proventos=True,
        news_limit=7,
        cvm_limit=8,
        force_refresh=(refresh == "1"),
    )


@app.get("/api/user-state")
async def api_user_state_get() -> dict[str, Any]:
    return read_json_file(USER_STATE_PATH, default=get_default_user_state())


@app.post("/api/user-state")
async def api_user_state_post(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corpo JSON inválido.")
    if body is None:
        raise HTTPException(status_code=400, detail="Corpo JSON inválido.")
    write_json_file(USER_STATE_PATH, body)
    return {"ok": True}


@app.get("/api/config")
async def api_config_get() -> dict[str, Any]:
    cfg = load_config(ROOT_DIR)
    api_key = str(cfg.get("apiKey") or "").strip()
    has_key = bool(api_key)
    return {
        "aiProvider": str(cfg.get("aiProvider") or "local"),
        "model": str(cfg.get("model") or "gemini-helium"),
        "thinkingLevel": str(cfg.get("thinkingLevel") or "XHIGH"),
        "hasApiKey": has_key,
        "maskedApiKey": mask_api_key(api_key) if has_key else "",
        "ollamaUrl": str(cfg.get("ollamaUrl") or "http://localhost:11434"),
        "autoSyncMinutes": int(cfg.get("autoSyncMinutes") if cfg.get("autoSyncMinutes") is not None else 30),
        "webhookUrl": str(cfg.get("webhookUrl") or ""),
        "allowFallback": bool(cfg.get("allowFallback")),
        "useWebIntel": bool(cfg.get("useWebIntel") if cfg.get("useWebIntel") is not None else True),
        "rpmLimit": int(cfg.get("rpmLimit") or 5),
        "tpmLimit": int(cfg.get("tpmLimit") or 250000),
        "rpdLimit": int(cfg.get("rpdLimit") or 20),
        "aiCacheMinutes": int(cfg.get("aiCacheMinutes") or 360),
        "quota": get_ai_quota_status(root_dir=ROOT_DIR, config=cfg),
    }


@app.post("/api/config")
async def api_config_post(request: Request) -> dict[str, Any]:
    body = await request.json()
    current = load_config(ROOT_DIR)
    if "aiProvider" in body and body["aiProvider"] is not None:
        current["aiProvider"] = str(body["aiProvider"])
    if "model" in body and body["model"] is not None:
        current["model"] = str(body["model"])
    if "thinkingLevel" in body and body["thinkingLevel"] is not None:
        current["thinkingLevel"] = str(body["thinkingLevel"]).strip().upper()
    if "ollamaUrl" in body and body["ollamaUrl"] is not None:
        current["ollamaUrl"] = str(body["ollamaUrl"])
    if "autoSyncMinutes" in body and body["autoSyncMinutes"] is not None:
        current["autoSyncMinutes"] = int(body["autoSyncMinutes"])
    if "webhookUrl" in body and body["webhookUrl"] is not None:
        current["webhookUrl"] = str(body["webhookUrl"])
    if "allowFallback" in body and body["allowFallback"] is not None:
        current["allowFallback"] = bool(body["allowFallback"])
    if "useWebIntel" in body and body["useWebIntel"] is not None:
        current["useWebIntel"] = bool(body["useWebIntel"])
    if "rpmLimit" in body and body["rpmLimit"] is not None:
        current["rpmLimit"] = max(1, int(body["rpmLimit"]))
    if "tpmLimit" in body and body["tpmLimit"] is not None:
        current["tpmLimit"] = max(1000, int(body["tpmLimit"]))
    if "rpdLimit" in body and body["rpdLimit"] is not None:
        current["rpdLimit"] = max(1, int(body["rpdLimit"]))
    if "aiCacheMinutes" in body and body["aiCacheMinutes"] is not None:
        current["aiCacheMinutes"] = max(1, int(body["aiCacheMinutes"]))
    if body.get("apiKey") and str(body["apiKey"]).strip():
        current["apiKey"] = str(body["apiKey"]).strip()
    elif body.get("clearApiKey") is True:
        current["apiKey"] = ""
    save_config(ROOT_DIR, current)
    return {"ok": True}


@app.get("/api/ai-quota")
async def api_ai_quota_get() -> dict[str, Any]:
    cfg = load_config(ROOT_DIR)
    return get_ai_quota_status(root_dir=ROOT_DIR, config=cfg)


@app.post("/api/ai-quota/reset")
async def api_ai_quota_reset() -> dict[str, Any]:
    reset_ai_quota(ROOT_DIR)
    cfg = load_config(ROOT_DIR)
    return get_ai_quota_status(root_dir=ROOT_DIR, config=cfg)


@app.post("/api/ai-analyze")
async def api_ai_analyze(request: Request) -> dict[str, Any]:
    body = await request.json()
    cfg = load_config(ROOT_DIR)
    res = await invoke_ai_analysis(body, cfg, root_dir=ROOT_DIR)
    if res.get("llmError"):
        write_server_log(ROOT_DIR, f"AI aviso ({res.get('mode')}): {res['llmError']}")
    return res


@app.post("/api/test-ai")
async def api_test_ai(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    saved = load_config(ROOT_DIR)
    merged_cfg = {
        "aiProvider": str(body.get("aiProvider") or saved.get("aiProvider") or "local"),
        "model": str(body.get("model") or saved.get("model") or "gemini-helium"),
        "thinkingLevel": str(body.get("thinkingLevel") or saved.get("thinkingLevel") or "XHIGH").strip().upper(),
        "apiKey": str(body["apiKey"]).strip() if (body.get("apiKey") and str(body["apiKey"]).strip()) else str(saved.get("apiKey") or ""),
        "ollamaUrl": str(body.get("ollamaUrl") or saved.get("ollamaUrl") or "http://localhost:11434"),
        "allowFallback": bool(body["allowFallback"]) if body.get("allowFallback") is not None else bool(saved.get("allowFallback")),
        "rpmLimit": int(body.get("rpmLimit") or saved.get("rpmLimit") or 5),
        "tpmLimit": int(body.get("tpmLimit") or saved.get("tpmLimit") or 250000),
        "rpdLimit": int(body.get("rpdLimit") or saved.get("rpdLimit") or 20),
    }
    return await test_ai_connection(merged_cfg, root_dir=ROOT_DIR)


@app.post("/api/test-webhook")
async def api_test_webhook(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        body = {}
    cfg = load_config(ROOT_DIR)
    url = str(body.get("webhookUrl") or cfg.get("webhookUrl") or "")
    stamp = datetime.now().strftime("%d/%m/%Y %H:%M")
    return await send_webhook_alert(url, f"ValuationIA B3: Teste de alerta automático concluído com sucesso! ({stamp})")


@app.get("/api/export.csv")
async def api_export_csv() -> Response:
    cache = read_json_file(CACHE_PATH)
    if not isinstance(cache, dict) or not cache.get("stocks"):
        cache = await sync_all_market_data(ROOT_DIR)
    csv_path = DATA_DIR / "ranking_valuation.csv"
    export_ranking_csv(csv_path, cache["stocks"], selic=float(cache.get("selic") or 13.75))
    return Response(
        content=csv_path.read_bytes(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="ranking_valuation_b3.csv"'},
    )


# ===== Portfolio Consolidator & Encrypted Vault API =====
def _locked_response() -> JSONResponse:
    return JSONResponse(
        status_code=423,
        content={"locked": True, "error": "Cofre bloqueado. Digite sua senha mestra para acessar sua carteira."},
    )


@app.get("/api/portfolio/vault-status")
async def api_pf_vault_status() -> dict[str, Any]:
    return get_vault_status(ROOT_DIR)


@app.post("/api/portfolio/vault/unlock")
async def api_pf_vault_unlock(request: Request) -> JSONResponse:
    body = await request.json()
    pw = str(body.get("password") or "")
    ok = unlock_vault(ROOT_DIR, pw)
    if not ok:
        return JSONResponse(status_code=401, content={"ok": False, "error": "Senha mestra incorreta."})
    return JSONResponse(content={"ok": True, "vaultStatus": get_vault_status(ROOT_DIR)})


@app.post("/api/portfolio/vault/lock")
async def api_pf_vault_lock() -> dict[str, Any]:
    lock_vault(ROOT_DIR)
    return {"ok": True, "vaultStatus": get_vault_status(ROOT_DIR)}


@app.post("/api/portfolio/vault/password")
async def api_pf_vault_password(request: Request) -> JSONResponse:
    body = await request.json()
    cur_pw = str(body.get("currentPassword") or "")
    new_pw = str(body.get("newPassword") or "")
    try:
        status = set_vault_password(ROOT_DIR, cur_pw, new_pw)
        return JSONResponse(content={"ok": True, "vaultStatus": status})
    except VaultLockedError:
        return _locked_response()
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.get("/api/portfolio/dashboard")
async def api_pf_dashboard(refresh_quotes: str = "0"):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    return await compute_portfolio_dashboard(
        ROOT_DIR,
        vault,
        get_vault_status(ROOT_DIR),
        refresh_quotes=(refresh_quotes == "1"),
    )


@app.get("/api/portfolio/tickers")
async def api_pf_tickers() -> dict[str, Any]:
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return {"locked": True, "tickers": [], "stockTickers": []}
    return {"locked": False, **get_active_portfolio_tickers(vault.get("transactions") or [])}


@app.get("/api/portfolio/asset-lookup")
async def api_pf_asset_lookup(q: str = "", asset_class: str = "") -> dict[str, Any]:
    items = await search_assets(ROOT_DIR, q, limit=15, asset_class=(asset_class or None))
    return {"items": items}


@app.post("/api/portfolio/transactions")
async def api_pf_add_tx(request: Request):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    body = await request.json()
    ticker = str(body.get("ticker") or "").strip().upper()
    if not ticker:
        raise HTTPException(status_code=400, detail="Informe o ticker ou nome do ativo.")
    qty = parse_pt_number(body.get("quantity"))
    unit_p = parse_pt_number(body.get("unitPrice"))
    if qty is None or qty <= 0:
        raise HTTPException(status_code=400, detail="Quantidade deve ser maior que zero.")
    if unit_p is None or unit_p < 0:
        raise HTTPException(status_code=400, detail="Preço unitário inválido.")

    tx: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "date": str(body.get("date") or datetime.now().strftime("%Y-%m-%d"))[:10],
        "operation": str(body.get("operation") or "compra").lower(),
        "assetClass": str(body.get("assetClass") or "acao").lower(),
        "ticker": ticker,
        "name": str(body.get("name") or ticker).strip(),
        "quantity": round(qty, 10),
        "unitPrice": round(unit_p, 6),
        "fees": round(parse_pt_number(body.get("fees")) or 0.0, 2),
        "broker": str(body.get("broker") or "").strip(),
        "sector": str(body.get("sector") or "").strip(),
        "notes": str(body.get("notes") or "").strip(),
        "source": "manual",
    }
    if tx["assetClass"] == "renda_fixa":
        tx["indexer"] = str(body.get("indexer") or "CDI").upper()
        tx["rate"] = parse_pt_number(body.get("rate")) if parse_pt_number(body.get("rate")) is not None else 100.0
        tx["maturityDate"] = str(body.get("maturityDate") or "").strip()[:10]
        tx["isTaxExempt"] = bool(body.get("isTaxExempt"))
        if body.get("manualCurrentValue") is not None and str(body.get("manualCurrentValue")).strip() != "":
            tx["manualCurrentValue"] = parse_pt_number(body.get("manualCurrentValue"))

    vault["transactions"].append(tx)
    write_vault(ROOT_DIR, vault)
    return {"ok": True, "transaction": tx}


@app.put("/api/portfolio/transactions/{tx_id}")
async def api_pf_update_tx(tx_id: str, request: Request):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    body = await request.json()
    found = None
    for tx in vault["transactions"]:
        if tx.get("id") == tx_id:
            found = tx
            break
    if not found:
        raise HTTPException(status_code=404, detail="Lançamento não encontrado.")

    for field in ("date", "operation", "assetClass", "ticker", "name", "broker", "sector", "notes", "indexer", "maturityDate"):
        if field in body and body[field] is not None:
            val = str(body[field]).strip()
            if field == "ticker" or field == "indexer":
                val = val.upper()
            elif field in ("operation", "assetClass"):
                val = val.lower()
            elif field in ("date", "maturityDate"):
                val = val[:10]
            found[field] = val
    for num_field in ("quantity", "unitPrice", "fees", "rate", "manualCurrentValue"):
        if num_field in body:
            parsed = parse_pt_number(body[num_field])
            if num_field == "quantity":
                if parsed is None or parsed <= 0:
                    raise HTTPException(status_code=400, detail="Quantidade deve ser maior que zero.")
                found[num_field] = round(parsed, 10)
            elif parsed is not None:
                if num_field == "unitPrice":
                    found[num_field] = round(parsed, 6)
                elif num_field == "fees":
                    found[num_field] = round(parsed, 2)
                else:
                    found[num_field] = parsed
    if "isTaxExempt" in body:
        found["isTaxExempt"] = bool(body["isTaxExempt"])

    write_vault(ROOT_DIR, vault)
    return {"ok": True, "transaction": found}


@app.delete("/api/portfolio/transactions/{tx_id}")
async def api_pf_delete_tx(tx_id: str):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    before = len(vault["transactions"])
    vault["transactions"] = [t for t in vault["transactions"] if t.get("id") != tx_id]
    if len(vault["transactions"]) == before:
        raise HTTPException(status_code=404, detail="Lançamento não encontrado.")
    write_vault(ROOT_DIR, vault)
    return {"ok": True}


@app.post("/api/portfolio/dividends")
async def api_pf_add_div(request: Request):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    body = await request.json()
    ticker = str(body.get("ticker") or "").strip().upper()
    net_val = parse_pt_number(body.get("netValue"))
    if not ticker or net_val is None or net_val <= 0:
        raise HTTPException(status_code=400, detail="Informe ticker e valor líquido > 0.")
    div = {
        "id": str(uuid.uuid4()),
        "payDate": str(body.get("payDate") or datetime.now().strftime("%Y-%m-%d"))[:10],
        "ticker": ticker,
        "assetClass": str(body.get("assetClass") or "acao").lower(),
        "type": str(body.get("type") or "dividendo").lower(),
        "quantity": parse_pt_number(body.get("quantity")),
        "unitValue": parse_pt_number(body.get("unitValue")),
        "netValue": round(net_val, 2),
        "source": "manual",
    }
    vault["dividends"].append(div)
    write_vault(ROOT_DIR, vault)
    return {"ok": True, "dividend": div}


@app.delete("/api/portfolio/dividends/{div_id}")
async def api_pf_delete_div(div_id: str):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    before = len(vault["dividends"])
    vault["dividends"] = [d for d in vault["dividends"] if d.get("id") != div_id]
    if len(vault["dividends"]) == before:
        raise HTTPException(status_code=404, detail="Provento não encontrado.")
    write_vault(ROOT_DIR, vault)
    return {"ok": True}


@app.get("/api/portfolio/dividends/upcoming")
async def api_pf_upcoming_divs(refresh: str = "0"):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    txs = list(vault.get("transactions") or [])
    divs = list(vault.get("dividends") or [])
    div_tks = {
        str(tx.get("ticker") or "").strip().upper(): str(tx.get("assetClass") or "acao").lower()
        for tx in txs
        if str(tx.get("assetClass") or "").lower() in ("acao", "fii", "bdr", "etf") and tx.get("ticker")
    }
    upcoming_cat = await get_upcoming_dividends_catalog(ROOT_DIR, div_tks, force_refresh=(refresh == "1"))
    holdings = compute_holdings_from_ledger(txs, divs, {}, {"selic": 13.75})
    up = compute_upcoming_dividends(holdings, txs, divs, upcoming_cat)
    return {
        "ok": True,
        "upcomingDividends": up["items"],
        "upcomingDividendsSummary": up["summary"],
    }


@app.post("/api/portfolio/dividends/sync")
async def api_pf_sync_divs():
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    summary = await sync_portfolio_dividends_from_yahoo(ROOT_DIR, vault)
    if summary["addedCount"] > 0 or summary.get("removedLegacy", 0) > 0:
        write_vault(ROOT_DIR, vault)
    return {"ok": True, **summary}


@app.post("/api/portfolio/import-b3")
async def api_pf_import_b3(
    file: UploadFile = File(...),
    preview: bool = Form(False),
    skip_liquidacao: bool = Form(False),
):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()

    content = await file.read()
    filename = file.filename or "b3_export.xlsx"

    stocks_cache = read_json_file(CACHE_PATH) or {}
    stock_tks = {s["ticker"] for s in (stocks_cache.get("stocks") or [])}
    fii_cat, brapi_cat = await asyncio.gather(
        get_fii_catalog(ROOT_DIR),
        get_brapi_multi_catalog(ROOT_DIR),
    )
    fii_tks = set(fii_cat.keys())
    etf_tks = {tk for tk, info in brapi_cat.items() if info.get("assetClass") == "etf"}
    brapi_names = {tk: str(info.get("name") or "") for tk, info in brapi_cat.items() if info.get("name")}

    existing_tx_hashes = {str(t.get("importHash") or "") for t in vault["transactions"] if t.get("importHash")}
    existing_div_hashes = {str(d.get("importHash") or "") for d in vault["dividends"] if d.get("importHash")}

    has_neg = any(t.get("b3Origin") == "b3_negociacao" for t in vault["transactions"])
    has_mov_liq = any(
        t.get("b3Origin") == "b3_movimentacao"
        and t.get("assetClass") != "renda_fixa"
        and t.get("operation") in ("compra", "venda")
        for t in vault["transactions"]
    )
    effective_skip_liq = bool(skip_liquidacao or has_neg)

    parsed = parse_b3_file(
        file_bytes=content,
        filename=filename,
        existing_tx_hashes=existing_tx_hashes,
        existing_div_hashes=existing_div_hashes,
        fii_tickers=fii_tks,
        stock_tickers=stock_tks,
        etf_tickers=etf_tks,
        brapi_names=brapi_names,
        skip_liquidacao=effective_skip_liq,
    )

    if (
        parsed["formatDetected"] == "b3_movimentacao"
        and has_neg
        and not skip_liquidacao
        and parsed["liquidacaoSkipped"] > 0
    ):
        parsed["warnings"].insert(
            0,
            "Compras/vendas (Transferência - Liquidação) ignoradas automaticamente porque você já importou o extrato de Negociação; proventos, Tesouro e eventos foram mantidos.",
        )
    elif parsed["formatDetected"] == "b3_negociacao" and has_mov_liq:
        parsed["warnings"].insert(
            0,
            "Atenção: o cofre já possui compras/vendas importadas via extrato de Movimentação. Confirmar este extrato de Negociação pode duplicar operações do mesmo período.",
        )

    if not preview and (parsed["transactions"] or parsed["dividends"]):
        vault["transactions"].extend(parsed["transactions"])
        if parsed["dividends"]:
            # Remove any synced estimates that match the official B3 dividends being imported
            sync_candidates = [d for d in vault["dividends"] if str(d.get("source") or "") in ("div_sync", "yahoo_sync")]
            if sync_candidates:
                drop_ids: set[str] = set()
                for b3_d in parsed["dividends"]:
                    mid = _is_duplicate_dividend(b3_d, sync_candidates, drop_ids)
                    if mid:
                        drop_ids.add(mid)
                if drop_ids:
                    vault["dividends"] = [d for d in vault["dividends"] if str(d.get("id") or "") not in drop_ids]
        vault["dividends"].extend(parsed["dividends"])
        vault.setdefault("b3Imports", []).insert(
            0,
            {
                "date": datetime.now().strftime("%d/%m/%Y %H:%M"),
                "filename": filename,
                "format": parsed["formatDetected"],
                "txAdded": len(parsed["transactions"]),
                "divAdded": len(parsed["dividends"]),
                "duplicatesSkipped": parsed["duplicatesSkipped"],
            },
        )
        vault["b3Imports"] = vault["b3Imports"][:20]
        write_vault(ROOT_DIR, vault)

    return {
        "ok": True,
        "preview": preview,
        "filename": filename,
        "formatDetected": parsed["formatDetected"],
        "formatLabel": parsed["formatLabel"],
        "txCount": len(parsed["transactions"]),
        "divCount": len(parsed["dividends"]),
        "duplicatesSkipped": parsed["duplicatesSkipped"],
        "liquidacaoSkipped": parsed["liquidacaoSkipped"],
        "warnings": parsed["warnings"],
        "totalRowsRead": parsed["totalRowsRead"],
        "sampleTransactions": parsed["transactions"][:12],
        "sampleDividends": parsed["dividends"][:12],
    }


@app.post("/api/portfolio/targets")
async def api_pf_targets(request: Request):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    body = await request.json()
    by_class = body.get("byClass")
    if not isinstance(by_class, dict):
        raise HTTPException(status_code=400, detail="Formato inválido para metas.")
    cleaned = {}
    for k in ("acao", "fii", "renda_fixa", "etf", "bdr", "cripto"):
        cleaned[k] = max(0.0, float(parse_pt_number(by_class.get(k)) or 0.0))
    vault["targets"] = {"byClass": cleaned}
    write_vault(ROOT_DIR, vault)
    return {"ok": True, "targets": vault["targets"]}


@app.post("/api/portfolio/rebalance")
async def api_pf_rebalance(request: Request):
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    body = await request.json()
    contrib = float(parse_pt_number(body.get("contribution")) or 0.0)
    targets = body.get("byClass")
    if isinstance(targets, dict):
        cleaned = {k: max(0.0, float(parse_pt_number(targets.get(k)) or 0.0)) for k in ("acao", "fii", "renda_fixa", "etf", "bdr", "cripto")}
    else:
        cleaned = None
    dash = await compute_portfolio_dashboard(ROOT_DIR, vault, get_vault_status(ROOT_DIR), refresh_quotes=False)
    return compute_rebalancing(dash, contribution_amount=contrib, targets_by_class=cleaned)


@app.post("/api/portfolio/ai-analyze")
async def api_pf_ai_analyze():
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    dash = await compute_portfolio_dashboard(ROOT_DIR, vault, get_vault_status(ROOT_DIR), refresh_quotes=False)
    web_prompt = build_portfolio_ai_prompt(dash)
    cfg = load_config(ROOT_DIR)
    provider = str(cfg.get("aiProvider") or "local").strip().lower()

    if not dash["holdings"]:
        return {
            "llmUsed": False,
            "provider": "Motor Quantitativo Local",
            "modelUsed": "Quantitativo Local",
            "thinkingLevel": None,
            "markdown": "### Carteira vazia\n\nAdicione ativos em **+ Novo Lançamento** ou importe sua planilha da B3 antes de rodar o diagnóstico da carteira.",
            "webPrompt": web_prompt,
            "analyzedAt": datetime.now().strftime("%d/%m/%Y %H:%M"),
            "quota": get_ai_quota_status(ROOT_DIR, cfg),
        }

    kpis = dash["kpis"]
    local_md = "\n".join(
        [
            "### Diagnóstico Quantitativo da Carteira",
            f"**Patrimônio:** R$ {kpis['totalValue']:,.2f} | **Rentabilidade Total:** {kpis['totalProfitPct']:.2f}% | **YoC 12M:** {kpis['yocPct']:.2f}%".replace(",", "_").replace(".", ",").replace("_", "."),
            "",
            "**Insights detectados:**",
            *[f"- **{ins['title']}:** {ins['text']}" for ins in dash["insights"]],
            "",
            "Você também pode copiar o **Prompt p/ Gemini Web** acima para uma análise aprofundada com pesquisa na internet (0 RPD).",
        ]
    )

    llm_used = False
    llm_res = None
    llm_error = None
    if provider != "local":
        est_in = int(math.ceil(len(web_prompt) / 3.5))
        q_check = test_ai_quota_allowance(ROOT_DIR, cfg, estimated_input_tokens=est_in) if provider == "gemini" else {"allowed": True}
        if not q_check["allowed"]:
            llm_error = q_check["reason"]
        else:
            try:
                llm_res = await invoke_external_llm(cfg, web_prompt, max_output_tokens=1100)
                if llm_res and str(llm_res.get("text") or "").strip():
                    llm_used = True
                    if provider == "gemini":
                        u = llm_res.get("usage") or {}
                        record_ai_quota_usage(
                            ROOT_DIR,
                            llm_res["modelUsed"],
                            int(u.get("promptTokens") or est_in),
                            int(u.get("totalTokens") or est_in + 400),
                        )
            except Exception as exc:
                llm_error = str(exc)

    return {
        "llmUsed": llm_used,
        "provider": provider if llm_used else "Motor Quantitativo Local",
        "modelUsed": llm_res["modelUsed"] if llm_used else "Quantitativo Local",
        "thinkingLevel": llm_res.get("thinkingLevel") if llm_used else None,
        "latencyMs": llm_res["latencyMs"] if llm_used else 0,
        "usage": llm_res.get("usage") if llm_used else None,
        "llmError": llm_error,
        "markdown": llm_res["text"] if llm_used else local_md,
        "webPrompt": web_prompt,
        "analyzedAt": datetime.now().strftime("%d/%m/%Y %H:%M"),
        "quota": get_ai_quota_status(ROOT_DIR, cfg),
    }


@app.get("/api/portfolio/export.csv")
async def api_pf_export_csv():
    try:
        vault = read_vault(ROOT_DIR)
    except VaultLockedError:
        return _locked_response()
    dash = await compute_portfolio_dashboard(ROOT_DIR, vault, get_vault_status(ROOT_DIR), refresh_quotes=False)
    content = export_portfolio_csv(dash["holdings"])
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="minha_carteira_consolidada.csv"'},
    )


@app.get("/")
async def serve_root() -> FileResponse:
    return FileResponse(PUBLIC_DIR / "index.html", media_type="text/html; charset=utf-8")


@app.get("/{full_path:path}")
async def serve_static(full_path: str) -> Response:
    rel = full_path.strip("/") or "index.html"
    candidate = (PUBLIC_DIR / rel).resolve()
    public_resolved = PUBLIC_DIR.resolve()
    if not candidate.is_relative_to(public_resolved) or not candidate.is_file():
        return Response(content="404 - Recurso não encontrado", status_code=404, media_type="text/plain; charset=utf-8")
    mime, _ = mimetypes.guess_type(str(candidate))
    if candidate.suffix.lower() == ".js":
        mime = "application/javascript; charset=utf-8"
    elif candidate.suffix.lower() in {".html", ".css", ".json"}:
        mime = f"{mime or 'text/plain'}; charset=utf-8"
    return FileResponse(candidate, media_type=mime or "application/octet-stream")
