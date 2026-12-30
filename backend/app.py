from __future__ import annotations

import asyncio
import hmac
import math
import mimetypes
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from urllib.parse import parse_qsl, unquote, urlencode

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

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
from backend.auth import (
    OAUTH_STATE_COOKIE_NAME,
    authenticate_user,
    build_google_authorize_url,
    build_public_base_url,
    change_user_password,
    clear_oauth_state_cookie,
    clear_session_cookie,
    create_oauth_state,
    exchange_google_code_for_userinfo,
    get_current_user_from_request,
    get_google_oauth_config,
    get_user_count,
    get_user_vault_status,
    has_legacy_local_vault,
    lock_user_vault,
    login_or_register_google_user,
    read_user_config,
    read_user_portfolio,
    read_user_state,
    register_user,
    set_oauth_state_cookie,
    set_session_cookie,
    set_user_vault_password,
    unlock_user_vault,
    update_user_profile,
    user_quota_root,
    verify_oauth_state,
    write_user_config,
    write_user_portfolio,
    write_user_state,
)
from backend.b3_importer import parse_b3_file
from backend.database import (
    get_storage_backend_label,
    is_db_cache_enabled,
    read_db_market_cache,
    write_db_market_cache,
)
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
    get_default_config,
    mask_api_key,
    read_json_file,
    resolve_runtime_root,
    write_json_file,
    write_server_log,
)
from backend.valuation import export_ranking_csv, parse_pt_number
from backend.vault import VaultLockedError

ROOT_DIR = Path(__file__).resolve().parent.parent
PUBLIC_DIR = ROOT_DIR / "public"
DATA_DIR = ROOT_DIR / "data"
CACHE_PATH = DATA_DIR / "stocks_cache.json"
USER_STATE_PATH = DATA_DIR / "user_state.json"

app = FastAPI(title="B3 AI Valuation API", version="3.0.0")

_VERCEL_ENTRY_PATHS = {"/api/index.py", "/api/index", "/index.py", "/index", "/"}


class VercelPathMiddleware:
    """Restore original /api/* path when Vercel rewrites requests to /api/index.py?__vpath=..."""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            raw_qs = scope.get("query_string") or b""
            qs_pairs = parse_qsl(raw_qs.decode("latin-1"), keep_blank_values=True)
            vpath = None
            filtered_pairs = []
            for k, v in qs_pairs:
                if k == "__vpath":
                    vpath = v
                else:
                    filtered_pairs.append((k, v))

            cur_path = scope.get("path") or ""
            new_path = None
            if cur_path in _VERCEL_ENTRY_PATHS:
                if vpath is not None:
                    cleaned = unquote(vpath).lstrip("/")
                    new_path = f"/api/{cleaned}" if cleaned else "/api"
                else:
                    headers = {
                        (hk.decode("latin-1").lower() if isinstance(hk, (bytes, bytearray)) else str(hk).lower()): (
                            hv.decode("latin-1") if isinstance(hv, (bytes, bytearray)) else str(hv)
                        )
                        for hk, hv in (scope.get("headers") or [])
                    }
                    for hdr_name in ("x-vercel-original-path", "x-invoke-path"):
                        cand = headers.get(hdr_name, "").strip()
                        if cand.startswith("/api/") and not cand.startswith("/api/index"):
                            new_path = cand.split("?", 1)[0]
                            break

            if new_path is not None or vpath is not None:
                scope = dict(scope)
                if new_path is not None:
                    scope["path"] = new_path
                    scope["raw_path"] = new_path.encode("utf-8")
                scope["query_string"] = urlencode(filtered_pairs, doseq=True).encode("latin-1")

        await self.asgi_app(scope, receive, send)


app.add_middleware(VercelPathMiddleware)

_allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "").strip()
if _allowed_origins_env:
    _origins = [o.strip() for o in _allowed_origins_env.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type"],
    )
else:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type"],
    )


def _runtime_root() -> Path:
    return resolve_runtime_root(ROOT_DIR)


def _cache_path() -> Path:
    rt = _runtime_root()
    if rt == ROOT_DIR:
        return CACHE_PATH
    return rt / "data" / "stocks_cache.json"


STOCKS_CACHE_TTL_HOURS = 1.0
MANUAL_SYNC_COOLDOWN_SECONDS = 120
_MANUAL_SYNC_LAST_TS: dict[str, float] = {}


def _format_cooldown_pt(seconds: int) -> str:
    sec = max(0, int(seconds))
    if sec >= 60:
        mins, rem = divmod(sec, 60)
        return f"{mins} min" if rem == 0 else f"{mins}m {rem}s"
    return f"{sec}s"


def _get_sync_cooldown_remaining(
    rt: Path,
    key: str,
    cooldown_sec: int = MANUAL_SYNC_COOLDOWN_SECONDS,
) -> int:
    now = time.time()
    last_ts = float(_MANUAL_SYNC_LAST_TS.get(key) or 0.0)
    meta_path = rt / "data" / f"{key}.json"
    if is_db_cache_enabled():
        db_meta = read_db_market_cache(
            rt,
            key,
            max_age_hours=max(float(cooldown_sec) / 3600.0, 1.0 / 60.0),
            expected_type=dict,
        )
        if isinstance(db_meta, dict):
            last_ts = max(last_ts, float(db_meta.get("lastSyncTs") or 0.0))
    if meta_path.exists():
        try:
            disk_meta = read_json_file(meta_path)
            if isinstance(disk_meta, dict):
                last_ts = max(last_ts, float(disk_meta.get("lastSyncTs") or 0.0))
        except Exception:
            pass
    if last_ts <= 0.0:
        return 0
    _MANUAL_SYNC_LAST_TS[key] = last_ts
    return max(0, int(math.ceil(cooldown_sec - (now - last_ts))))


def _record_sync_timestamp(rt: Path, key: str, ts: float | None = None) -> None:
    now = float(time.time() if ts is None else ts)
    _MANUAL_SYNC_LAST_TS[key] = now
    payload = {"lastSyncTs": now}
    try:
        ensure_directory(rt / "data")
        write_json_file(rt / "data" / f"{key}.json", payload)
    except Exception:
        pass
    if is_db_cache_enabled():
        write_db_market_cache(rt, key, payload)


def _load_stocks_cache(max_age_hours: float = STOCKS_CACHE_TTL_HOURS) -> dict[str, Any] | None:
    cp = _cache_path()
    if cp.exists():
        age_hours = (time.time() - cp.stat().st_mtime) / 3600.0
        if age_hours < max_age_hours:
            cached = read_json_file(cp)
            if isinstance(cached, dict) and cached.get("stocks"):
                return cached
    if is_db_cache_enabled():
        db_cached = read_db_market_cache(_runtime_root(), "stocks_cache", max_age_hours=max_age_hours, expected_type=dict)
        if isinstance(db_cached, dict) and db_cached.get("stocks"):
            try:
                write_json_file(cp, db_cached)
            except Exception:
                pass
            return db_cached
    return None


async def _sync_and_store_stocks_cache() -> dict[str, Any]:
    rt = _runtime_root()
    ensure_directory(rt / "data")
    cache = await sync_all_market_data(rt)
    if is_db_cache_enabled() and isinstance(cache, dict) and cache.get("stocks"):
        write_db_market_cache(rt, "stocks_cache", cache)
    return cache


def _require_user(request: Request) -> dict[str, Any]:
    user = get_current_user_from_request(request, _runtime_root())
    if user is None:
        raise HTTPException(status_code=401, detail="Faça login para acessar sua carteira e configurações.")
    return user


def _locked_response() -> JSONResponse:
    return JSONResponse(
        status_code=423,
        content={"locked": True, "error": "Cofre bloqueado. Digite sua senha mestra secundária para acessar sua carteira."},
    )


def _empty_user_state() -> dict[str, Any]:
    return {"favorites": [], "portfolio": [], "projections": {}, "presets": {}}


def _public_config_payload(cfg: dict[str, Any], quota: dict[str, Any]) -> dict[str, Any]:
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
        "quota": quota,
    }


@app.middleware("http")
async def no_store_headers(request: Request, call_next):
    try:
        response = await call_next(request)
    except Exception as exc:
        write_server_log(_runtime_root(), f"HTTP 500 ({request.url.path}): {exc}")
        return JSONResponse(status_code=500, content={"error": str(exc)})
    response.headers["Cache-Control"] = "no-store"
    return response


# ===== Public Health & Market Data Endpoints =====
@app.get("/api/health")
async def api_health() -> dict[str, Any]:
    cache = _load_stocks_cache(max_age_hours=24.0) or read_json_file(_cache_path())
    selic = cache.get("selic") if isinstance(cache, dict) and cache.get("selic") else (await get_bcb_selic())["rate"]
    return {
        "ok": True,
        "backend": "python-fastapi",
        "selic": selic,
        "cachedCount": int(cache.get("count") or 0) if isinstance(cache, dict) else 0,
        "updatedAt": cache.get("updatedAt") if isinstance(cache, dict) else None,
        "storageBackend": get_storage_backend_label(_runtime_root()),
    }


@app.get("/api/stocks")
async def api_stocks() -> dict[str, Any]:
    cache = _load_stocks_cache()
    if not isinstance(cache, dict) or not cache.get("stocks"):
        cache = await _sync_and_store_stocks_cache()
    return cache


@app.post("/api/sync")
async def api_sync():
    rt = _runtime_root()
    remaining = _get_sync_cooldown_remaining(rt, "manual_sync_meta")
    if remaining > 0:
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": str(remaining)},
            content={
                "error": f"Aguarde {_format_cooldown_pt(remaining)} antes de sincronizar novamente.",
                "retryAfterSeconds": remaining,
                "cooldownSeconds": MANUAL_SYNC_COOLDOWN_SECONDS,
            },
        )
    cache = await _sync_and_store_stocks_cache()
    _record_sync_timestamp(rt, "manual_sync_meta")
    return {**cache, "cooldownSeconds": MANUAL_SYNC_COOLDOWN_SECONDS}


@app.get("/api/validate")
async def api_validate(live: str = "0") -> dict[str, Any]:
    return await test_market_data_quality(_runtime_root(), include_live=(live == "1"))


@app.get("/api/stock")
async def api_stock(ticker: str = "") -> dict[str, Any]:
    if not ticker or not ticker.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'ticker' obrigatório.")
    tk = ticker.strip().upper()
    cache = _load_stocks_cache() or read_json_file(_cache_path())
    base = None
    if isinstance(cache, dict):
        for s in cache.get("stocks") or []:
            if s.get("ticker") == tk:
                base = s
                break
    deep = await get_stock_deep_dive(_runtime_root(), tk)
    return {"ticker": tk, "base": base, "deepDive": deep}


@app.get("/api/intel")
async def api_intel(ticker: str = "", refresh: str = "0") -> dict[str, Any]:
    if not ticker or not ticker.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'ticker' obrigatório.")
    tk = ticker.strip().upper()
    company_name = ""
    cache = _load_stocks_cache() or read_json_file(_cache_path())
    if isinstance(cache, dict):
        for s in cache.get("stocks") or []:
            if s.get("ticker") == tk and s.get("companyName"):
                company_name = str(s["companyName"])
                break
    return await get_stock_public_intel(
        root_dir=_runtime_root(),
        ticker=tk,
        company_name=company_name,
        include_proventos=True,
        news_limit=7,
        cvm_limit=8,
        force_refresh=(refresh == "1"),
    )


@app.get("/api/export.csv")
async def api_export_csv() -> Response:
    rt = _runtime_root()
    cache = _load_stocks_cache()
    if not isinstance(cache, dict) or not cache.get("stocks"):
        cache = await _sync_and_store_stocks_cache()
    data_dir = ensure_directory(rt / "data")
    csv_path = data_dir / "ranking_valuation.csv"
    export_ranking_csv(csv_path, cache["stocks"], selic=float(cache.get("selic") or 13.75))
    return Response(
        content=csv_path.read_bytes(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="ranking_valuation_b3.csv"'},
    )


# ===== Authentication & User Account Endpoints =====
@app.get("/api/auth/me")
async def api_auth_me(request: Request) -> dict[str, Any]:
    rt = _runtime_root()
    user = get_current_user_from_request(request, rt)
    return {
        "authenticated": user is not None,
        "user": user,
        "hasLegacyLocalVault": has_legacy_local_vault(rt, legacy_root_dir=rt),
        "userCount": get_user_count(rt),
        "storageBackend": get_storage_backend_label(rt),
        "googleAuthEnabled": get_google_oauth_config()["enabled"],
    }


@app.get("/api/auth/google/start")
async def api_auth_google_start(request: Request, import_local: str = "0") -> RedirectResponse:
    gcfg = get_google_oauth_config()
    if not gcfg["enabled"]:
        return RedirectResponse(url="/?auth_error=google_not_configured", status_code=302)
    rt = _runtime_root()
    state = create_oauth_state(rt, import_local=(import_local == "1"))
    redirect_uri = f"{build_public_base_url(request)}/api/auth/google/callback"
    auth_url = build_google_authorize_url(gcfg["clientId"], redirect_uri, state)
    resp = RedirectResponse(url=auth_url, status_code=302)
    set_oauth_state_cookie(resp, request, state)
    return resp


@app.get("/api/auth/google/callback")
async def api_auth_google_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    rt = _runtime_root()
    if error:
        resp = RedirectResponse(url="/?auth_error=google_cancelled", status_code=302)
        clear_oauth_state_cookie(resp)
        return resp

    cookie_state = request.cookies.get(OAUTH_STATE_COOKIE_NAME) or ""
    if not state or not cookie_state or not hmac.compare_digest(cookie_state, state):
        resp = RedirectResponse(url="/?auth_error=google_state", status_code=302)
        clear_oauth_state_cookie(resp)
        return resp

    state_payload = verify_oauth_state(rt, state)
    if state_payload is None or not code:
        resp = RedirectResponse(url="/?auth_error=google_state", status_code=302)
        clear_oauth_state_cookie(resp)
        return resp

    try:
        redirect_uri = f"{build_public_base_url(request)}/api/auth/google/callback"
        info = await exchange_google_code_for_userinfo(code, redirect_uri)
        user, meta = login_or_register_google_user(
            rt,
            sub=info["sub"],
            email=info["email"],
            name=info["name"],
            picture=info["picture"],
            import_local_data=bool(state_payload.get("imp")),
            legacy_root_dir=rt,
        )
    except Exception as exc:
        write_server_log(rt, f"Google OAuth callback error: {exc}")
        resp = RedirectResponse(url="/?auth_error=google_failed", status_code=302)
        clear_oauth_state_cookie(resp)
        return resp

    target = "/?auth=google_ok&legacy_imported=1" if meta.get("legacyImported") else "/?auth=google_ok"
    resp = RedirectResponse(url=target, status_code=302)
    set_session_cookie(resp, request, rt, user)
    clear_oauth_state_cookie(resp)
    return resp


@app.post("/api/auth/register")
async def api_auth_register(request: Request) -> JSONResponse:
    rt = _runtime_root()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Corpo JSON inválido."})
    name = str(body.get("name") or "")
    email = str(body.get("email") or "")
    password = str(body.get("password") or "")
    import_local = bool(body.get("importLocalData"))
    try:
        user, meta = register_user(
            rt,
            name=name,
            email=email,
            password=password,
            import_local_data=import_local,
            legacy_root_dir=rt,
        )
    except FileExistsError as exc:
        return JSONResponse(status_code=409, content={"ok": False, "error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})

    resp = JSONResponse(
        content={
            "ok": True,
            "user": user,
            "legacyImported": meta["legacyImported"],
            "legacyNote": meta["legacyNote"],
            "storageBackend": get_storage_backend_label(rt),
        }
    )
    set_session_cookie(resp, request, rt, user)
    return resp


@app.post("/api/auth/login")
async def api_auth_login(request: Request) -> JSONResponse:
    rt = _runtime_root()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Corpo JSON inválido."})
    email = str(body.get("email") or "")
    password = str(body.get("password") or "")
    user = authenticate_user(rt, email=email, password=password)
    if user is None:
        return JSONResponse(status_code=401, content={"ok": False, "error": "E-mail ou senha incorretos."})
    resp = JSONResponse(
        content={
            "ok": True,
            "user": user,
            "storageBackend": get_storage_backend_label(rt),
        }
    )
    set_session_cookie(resp, request, rt, user)
    return resp


@app.post("/api/auth/logout")
async def api_auth_logout(request: Request) -> JSONResponse:
    rt = _runtime_root()
    user = get_current_user_from_request(request, rt)
    if user is not None:
        lock_user_vault(rt, user["id"])
    resp = JSONResponse(content={"ok": True})
    clear_session_cookie(resp)
    return resp


@app.post("/api/auth/profile")
async def api_auth_profile(request: Request) -> JSONResponse:
    user = _require_user(request)
    rt = _runtime_root()
    body = await request.json()
    try:
        updated = update_user_profile(rt, user["id"], str(body.get("name") or ""))
        return JSONResponse(content={"ok": True, "user": updated})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.post("/api/auth/password")
async def api_auth_password(request: Request) -> JSONResponse:
    user = _require_user(request)
    rt = _runtime_root()
    body = await request.json()
    cur_pw = str(body.get("currentPassword") or "")
    new_pw = str(body.get("newPassword") or "")
    try:
        updated = change_user_password(rt, user["id"], cur_pw, new_pw)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})
    resp = JSONResponse(content={"ok": True, "user": updated})
    set_session_cookie(resp, request, rt, updated)
    return resp


# ===== Per-User State, Settings & AI Endpoints =====
@app.get("/api/user-state")
async def api_user_state_get(request: Request) -> dict[str, Any]:
    rt = _runtime_root()
    user = get_current_user_from_request(request, rt)
    if user is None:
        return {**_empty_user_state(), "guest": True}
    return read_user_state(rt, user["id"])


@app.post("/api/user-state")
async def api_user_state_post(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corpo JSON inválido.")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Corpo JSON inválido.")
    write_user_state(_runtime_root(), user["id"], body)
    return {"ok": True}


@app.get("/api/config")
async def api_config_get(request: Request) -> dict[str, Any]:
    rt = _runtime_root()
    user = get_current_user_from_request(request, rt)
    if user is None:
        defaults = get_default_config()
        return _public_config_payload(defaults, get_ai_quota_status(root_dir="", config=defaults))
    cfg = read_user_config(rt, user["id"])
    q_root = user_quota_root(rt, user["id"])
    return _public_config_payload(cfg, get_ai_quota_status(root_dir=q_root, config=cfg))


@app.post("/api/config")
async def api_config_post(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    rt = _runtime_root()
    body = await request.json()
    current = read_user_config(rt, user["id"])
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
    write_user_config(rt, user["id"], current)
    return {"ok": True}


@app.get("/api/ai-quota")
async def api_ai_quota_get(request: Request) -> dict[str, Any]:
    rt = _runtime_root()
    user = get_current_user_from_request(request, rt)
    if user is None:
        return get_ai_quota_status(root_dir="", config=get_default_config())
    cfg = read_user_config(rt, user["id"])
    return get_ai_quota_status(root_dir=user_quota_root(rt, user["id"]), config=cfg)


@app.post("/api/ai-quota/reset")
async def api_ai_quota_reset(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    rt = _runtime_root()
    q_root = user_quota_root(rt, user["id"])
    reset_ai_quota(q_root)
    cfg = read_user_config(rt, user["id"])
    return get_ai_quota_status(root_dir=q_root, config=cfg)


@app.post("/api/ai-analyze")
async def api_ai_analyze(request: Request) -> dict[str, Any]:
    rt = _runtime_root()
    body = await request.json()
    user = get_current_user_from_request(request, rt)
    if user is None:
        cfg = {**get_default_config(), "aiProvider": "local", "apiKey": ""}
        return await invoke_ai_analysis(body, cfg, root_dir=rt)
    cfg = read_user_config(rt, user["id"])
    res = await invoke_ai_analysis(body, cfg, root_dir=user_quota_root(rt, user["id"]), intel_root_dir=rt)
    if res.get("llmError"):
        write_server_log(rt, f"AI aviso ({user['id'][:8]} / {res.get('mode')}): {res['llmError']}")
    return res


@app.post("/api/test-ai")
async def api_test_ai(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    rt = _runtime_root()
    try:
        body = await request.json()
    except Exception:
        body = {}
    saved = read_user_config(rt, user["id"])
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
    return await test_ai_connection(merged_cfg, root_dir=user_quota_root(rt, user["id"]))


@app.post("/api/test-webhook")
async def api_test_webhook(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    rt = _runtime_root()
    try:
        body = await request.json()
    except Exception:
        body = {}
    cfg = read_user_config(rt, user["id"])
    url = str(body.get("webhookUrl") or cfg.get("webhookUrl") or "")
    stamp = datetime.now().strftime("%d/%m/%Y %H:%M")
    return await send_webhook_alert(url, f"B3 AI Valuation ({user['name']}): Teste de alerta automático concluído! ({stamp})")


# ===== Portfolio Consolidator & Per-User Encrypted Vault API =====
@app.get("/api/portfolio/vault-status")
async def api_pf_vault_status(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    return get_user_vault_status(_runtime_root(), user["id"])


@app.post("/api/portfolio/vault/unlock")
async def api_pf_vault_unlock(request: Request) -> JSONResponse:
    user = _require_user(request)
    rt = _runtime_root()
    body = await request.json()
    pw = str(body.get("password") or "")
    ok = unlock_user_vault(rt, user["id"], pw)
    if not ok:
        return JSONResponse(status_code=401, content={"ok": False, "error": "Senha mestra do cofre incorreta."})
    return JSONResponse(content={"ok": True, "vaultStatus": get_user_vault_status(rt, user["id"])})


@app.post("/api/portfolio/vault/lock")
async def api_pf_vault_lock(request: Request) -> dict[str, Any]:
    user = _require_user(request)
    rt = _runtime_root()
    lock_user_vault(rt, user["id"])
    return {"ok": True, "vaultStatus": get_user_vault_status(rt, user["id"])}


@app.post("/api/portfolio/vault/password")
async def api_pf_vault_password(request: Request) -> JSONResponse:
    user = _require_user(request)
    rt = _runtime_root()
    body = await request.json()
    cur_pw = str(body.get("currentPassword") or "")
    new_pw = str(body.get("newPassword") or "")
    try:
        status = set_user_vault_password(rt, user["id"], cur_pw, new_pw)
        return JSONResponse(content={"ok": True, "vaultStatus": status})
    except VaultLockedError:
        return _locked_response()
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.get("/api/portfolio/dashboard")
async def api_pf_dashboard(request: Request, refresh_quotes: str = "0"):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    want_refresh = refresh_quotes == "1"
    effective_refresh = False
    if want_refresh:
        effective_refresh = _get_sync_cooldown_remaining(rt, "portfolio_quotes_sync_meta") == 0
    dash = await compute_portfolio_dashboard(
        rt,
        vault,
        get_user_vault_status(rt, user["id"]),
        refresh_quotes=effective_refresh,
    )
    if effective_refresh:
        _record_sync_timestamp(rt, "portfolio_quotes_sync_meta")
    return dash


@app.get("/api/portfolio/tickers")
async def api_pf_tickers(request: Request) -> dict[str, Any]:
    rt = _runtime_root()
    user = get_current_user_from_request(request, rt)
    if user is None:
        return {"authenticated": False, "locked": False, "tickers": [], "stockTickers": []}
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return {"authenticated": True, "locked": True, "tickers": [], "stockTickers": []}
    return {"authenticated": True, "locked": False, **get_active_portfolio_tickers(vault.get("transactions") or [])}


@app.get("/api/portfolio/asset-lookup")
async def api_pf_asset_lookup(q: str = "", asset_class: str = "") -> dict[str, Any]:
    items = await search_assets(_runtime_root(), q, limit=15, asset_class=(asset_class or None))
    return {"items": items}


@app.post("/api/portfolio/transactions")
async def api_pf_add_tx(request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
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
    write_user_portfolio(rt, user["id"], vault)
    return {"ok": True, "transaction": tx}


@app.put("/api/portfolio/transactions/{tx_id}")
async def api_pf_update_tx(tx_id: str, request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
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
            if field in ("ticker", "indexer"):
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

    write_user_portfolio(rt, user["id"], vault)
    return {"ok": True, "transaction": found}


@app.delete("/api/portfolio/transactions/{tx_id}")
async def api_pf_delete_tx(tx_id: str, request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    before = len(vault["transactions"])
    vault["transactions"] = [t for t in vault["transactions"] if t.get("id") != tx_id]
    if len(vault["transactions"]) == before:
        raise HTTPException(status_code=404, detail="Lançamento não encontrado.")
    write_user_portfolio(rt, user["id"], vault)
    return {"ok": True}


@app.post("/api/portfolio/dividends")
async def api_pf_add_div(request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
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
    write_user_portfolio(rt, user["id"], vault)
    return {"ok": True, "dividend": div}


@app.delete("/api/portfolio/dividends/{div_id}")
async def api_pf_delete_div(div_id: str, request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    before = len(vault["dividends"])
    vault["dividends"] = [d for d in vault["dividends"] if d.get("id") != div_id]
    if len(vault["dividends"]) == before:
        raise HTTPException(status_code=404, detail="Provento não encontrado.")
    write_user_portfolio(rt, user["id"], vault)
    return {"ok": True}


@app.get("/api/portfolio/dividends/upcoming")
async def api_pf_upcoming_divs(request: Request, refresh: str = "0"):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    txs = list(vault.get("transactions") or [])
    divs = list(vault.get("dividends") or [])
    div_tks = {
        str(tx.get("ticker") or "").strip().upper(): str(tx.get("assetClass") or "acao").lower()
        for tx in txs
        if str(tx.get("assetClass") or "").lower() in ("acao", "fii", "bdr", "etf") and tx.get("ticker")
    }
    upcoming_cat = await get_upcoming_dividends_catalog(rt, div_tks, force_refresh=(refresh == "1"))
    holdings = compute_holdings_from_ledger(txs, divs, {}, {"selic": 13.75})
    up = compute_upcoming_dividends(holdings, txs, divs, upcoming_cat)
    return {
        "ok": True,
        "upcomingDividends": up["items"],
        "upcomingDividendsSummary": up["summary"],
    }


@app.post("/api/portfolio/dividends/sync")
async def api_pf_sync_divs(request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    summary = await sync_portfolio_dividends_from_yahoo(rt, vault)
    if summary["addedCount"] > 0 or summary.get("removedLegacy", 0) > 0:
        write_user_portfolio(rt, user["id"], vault)
    return {"ok": True, **summary}


@app.post("/api/portfolio/import-b3")
async def api_pf_import_b3(
    request: Request,
    file: UploadFile = File(...),
    preview: bool = Form(False),
    skip_liquidacao: bool = Form(False),
):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()

    content = await file.read()
    filename = file.filename or "b3_export.xlsx"

    stocks_cache = _load_stocks_cache() or read_json_file(_cache_path()) or {}
    stock_tks = {s["ticker"] for s in (stocks_cache.get("stocks") or [])}
    fii_cat, brapi_cat = await asyncio.gather(
        get_fii_catalog(rt),
        get_brapi_multi_catalog(rt),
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
        write_user_portfolio(rt, user["id"], vault)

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
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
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
    write_user_portfolio(rt, user["id"], vault)
    return {"ok": True, "targets": vault["targets"]}


@app.post("/api/portfolio/rebalance")
async def api_pf_rebalance(request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    body = await request.json()
    contrib = float(parse_pt_number(body.get("contribution")) or 0.0)
    targets = body.get("byClass")
    if isinstance(targets, dict):
        cleaned = {k: max(0.0, float(parse_pt_number(targets.get(k)) or 0.0)) for k in ("acao", "fii", "renda_fixa", "etf", "bdr", "cripto")}
    else:
        cleaned = None
    dash = await compute_portfolio_dashboard(rt, vault, get_user_vault_status(rt, user["id"]), refresh_quotes=False)
    return compute_rebalancing(dash, contribution_amount=contrib, targets_by_class=cleaned)


@app.post("/api/portfolio/ai-analyze")
async def api_pf_ai_analyze(request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    dash = await compute_portfolio_dashboard(rt, vault, get_user_vault_status(rt, user["id"]), refresh_quotes=False)
    web_prompt = build_portfolio_ai_prompt(dash)
    cfg = read_user_config(rt, user["id"])
    q_root = user_quota_root(rt, user["id"])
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
            "quota": get_ai_quota_status(q_root, cfg),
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
        q_check = test_ai_quota_allowance(q_root, cfg, estimated_input_tokens=est_in) if provider == "gemini" else {"allowed": True}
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
                            q_root,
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
        "quota": get_ai_quota_status(q_root, cfg),
    }


@app.get("/api/portfolio/export.csv")
async def api_pf_export_csv(request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    dash = await compute_portfolio_dashboard(rt, vault, get_user_vault_status(rt, user["id"]), refresh_quotes=False)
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
