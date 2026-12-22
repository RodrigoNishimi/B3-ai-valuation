from __future__ import annotations

import mimetypes
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response

from backend.ai_engine import (
    get_ai_quota_status,
    invoke_ai_analysis,
    reset_ai_quota,
    send_webhook_alert,
    test_ai_connection,
)
from backend.market_data import (
    get_bcb_selic,
    get_stock_deep_dive,
    sync_all_market_data,
    test_market_data_quality,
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
from backend.valuation import export_ranking_csv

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
