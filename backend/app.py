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
    reset_ai_quota,
    run_llm_with_quota,
    test_ai_connection,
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
    read_tiered_cache,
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
from backend.time_utils import fmt_brt_datetime, sanitize_ticker, today_brt_iso
from backend.valuation import build_ranking_csv_bytes, parse_pt_number
from backend.vault import VaultDecryptionError, VaultLockedError

ROOT_DIR = Path(__file__).resolve().parent.parent
PUBLIC_DIR = ROOT_DIR / "public"
DATA_DIR = ROOT_DIR / "data"
CACHE_PATH = DATA_DIR / "stocks_cache.json"
MAX_B3_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_USER_STATE_BYTES = 256 * 1024  # 256 KB
_ALLOWED_USER_STATE_KEYS = {"favorites", "portfolio", "projections", "presets"}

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
                elif os.getenv("VERCEL") == "1" or cur_path != "/":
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
_MANUAL_SYNC_LAST_TS: dict[tuple[str, str], float] = {}
_SYNC_LOCKS: dict[int, asyncio.Lock] = {}


def _get_sync_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lid = id(loop)
    lock = _SYNC_LOCKS.get(lid)
    if lock is None:
        lock = asyncio.Lock()
        _SYNC_LOCKS[lid] = lock
    return lock


async def _read_json_body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Corpo JSON inválido.")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Corpo JSON deve ser um objeto.")
    return body


def _decryption_error_response() -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={
            "error": "Não foi possível descriptografar sua carteira na nuvem. Verifique a variável APP_SECRET_KEY."
        },
    )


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
    mem_key = (str(rt), key)
    last_ts = float(_MANUAL_SYNC_LAST_TS.get(mem_key) or 0.0)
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
    _MANUAL_SYNC_LAST_TS[mem_key] = last_ts
    return max(0, int(math.ceil(cooldown_sec - (now - last_ts))))


def _record_sync_timestamp(rt: Path, key: str, ts: float | None = None) -> None:
    now = float(time.time() if ts is None else ts)
    _MANUAL_SYNC_LAST_TS[(str(rt), key)] = now
    payload = {"lastSyncTs": now}
    try:
        ensure_directory(rt / "data")
        write_json_file(rt / "data" / f"{key}.json", payload)
    except Exception:
        pass
    if is_db_cache_enabled():
        write_db_market_cache(rt, key, payload)


def _load_stocks_cache(
    max_age_hours: float = STOCKS_CACHE_TTL_HOURS,
    allow_stale_fallback: bool = False,
) -> dict[str, Any] | None:
    rt = _runtime_root()
    cp = _cache_path()
    cached = read_tiered_cache(rt, cp, "stocks_cache", max_age_hours=max_age_hours, expected_type=dict)
    if isinstance(cached, dict) and cached.get("stocks"):
        return cached
    if allow_stale_fallback:
        stale = read_tiered_cache(rt, cp, "stocks_cache", max_age_hours=168.0, expected_type=dict)
        if isinstance(stale, dict) and stale.get("stocks"):
            return stale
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
        response = JSONResponse(status_code=500, content={"error": "Erro interno do servidor."})
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    xf_proto = str(request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if xf_proto == "https" or str(request.url.scheme).lower() == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


# ===== Public Health & Market Data Endpoints =====
@app.get("/api/health")
async def api_health() -> dict[str, Any]:
    cache = _load_stocks_cache(max_age_hours=24.0, allow_stale_fallback=True) or read_json_file(_cache_path())
    selic = cache.get("selic") if isinstance(cache, dict) and cache.get("selic") else 13.75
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
    if isinstance(cache, dict) and cache.get("stocks"):
        return cache
    async with _get_sync_lock():
        cache = _load_stocks_cache()
        if not isinstance(cache, dict) or not cache.get("stocks"):
            cache = await _sync_and_store_stocks_cache()
        return cache


@app.post("/api/sync")
async def api_sync():
    rt = _runtime_root()
    async with _get_sync_lock():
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
        prev_ts = _MANUAL_SYNC_LAST_TS.get((str(rt), "manual_sync_meta"))
        _record_sync_timestamp(rt, "manual_sync_meta")
        try:
            cache = await _sync_and_store_stocks_cache()
        except Exception:
            if prev_ts is not None:
                _MANUAL_SYNC_LAST_TS[(str(rt), "manual_sync_meta")] = prev_ts
            else:
                _MANUAL_SYNC_LAST_TS.pop((str(rt), "manual_sync_meta"), None)
            raise
        return {**cache, "cooldownSeconds": MANUAL_SYNC_COOLDOWN_SECONDS}


@app.get("/api/validate")
async def api_validate(request: Request, live: str = "0") -> dict[str, Any]:
    rt = _runtime_root()
    allow_live = live == "1" and get_current_user_from_request(request, rt) is not None
    return await test_market_data_quality(rt, include_live=allow_live)


@app.get("/api/stock")
async def api_stock(ticker: str = "") -> dict[str, Any]:
    if not ticker or not ticker.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'ticker' obrigatório.")
    try:
        tk = sanitize_ticker(ticker)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    cache = _load_stocks_cache(allow_stale_fallback=True) or read_json_file(_cache_path())
    base = None
    if isinstance(cache, dict):
        for s in cache.get("stocks") or []:
            if s.get("ticker") == tk:
                base = s
                break
    deep = await get_stock_deep_dive(_runtime_root(), tk)
    return {"ticker": tk, "base": base, "deepDive": deep}


@app.get("/api/intel")
async def api_intel(request: Request, ticker: str = "", refresh: str = "0") -> dict[str, Any]:
    if not ticker or not ticker.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'ticker' obrigatório.")
    try:
        tk = sanitize_ticker(ticker)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    rt = _runtime_root()
    company_name = ""
    cache = _load_stocks_cache(allow_stale_fallback=True) or read_json_file(_cache_path())
    if isinstance(cache, dict):
        for s in cache.get("stocks") or []:
            if s.get("ticker") == tk and s.get("companyName"):
                company_name = str(s["companyName"])
                break
    allow_refresh = refresh == "1" and get_current_user_from_request(request, rt) is not None
    return await get_stock_public_intel(
        root_dir=rt,
        ticker=tk,
        company_name=company_name,
        include_proventos=True,
        news_limit=7,
        cvm_limit=8,
        force_refresh=allow_refresh,
    )


@app.get("/api/export.csv")
async def api_export_csv() -> Response:
    cache = _load_stocks_cache(allow_stale_fallback=True)
    if not isinstance(cache, dict) or not cache.get("stocks"):
        cache = await _sync_and_store_stocks_cache()
    csv_bytes = build_ranking_csv_bytes(cache["stocks"], selic=float(cache.get("selic") or 13.75))
    return Response(
        content=csv_bytes,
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
    clear_oauth_state_cookie(resp, request)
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
    clear_session_cookie(resp, request)
    return resp


@app.post("/api/auth/profile")
async def api_auth_profile(request: Request) -> JSONResponse:
    user = _require_user(request)
    rt = _runtime_root()
    body = await _read_json_body(request)
    try:
        updated = update_user_profile(rt, user["id"], str(body.get("name") or ""))
        return JSONResponse(content={"ok": True, "user": updated})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(exc)})


@app.post("/api/auth/password")
async def api_auth_password(request: Request) -> JSONResponse:
    user = _require_user(request)
    rt = _runtime_root()
    body = await _read_json_body(request)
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
    body = await _read_json_body(request)
    filtered = {k: body[k] for k in _ALLOWED_USER_STATE_KEYS if k in body}
    import json as _json

    if len(_json.dumps(filtered, ensure_ascii=False).encode("utf-8")) > MAX_USER_STATE_BYTES:
        raise HTTPException(status_code=413, detail="Estado do usuário excede o tamanho máximo permitido (256 KB).")
    write_user_state(_runtime_root(), user["id"], filtered)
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
    body = await _read_json_body(request)
    current = read_user_config(rt, user["id"])
    try:
        if "aiProvider" in body and body["aiProvider"] is not None:
            prov = str(body["aiProvider"]).strip().lower()
            if prov in ("local", "gemini", "groq", "openrouter", "ollama"):
                current["aiProvider"] = prov
        if "model" in body and body["model"] is not None:
            current["model"] = str(body["model"]).strip()[:120]
        if "thinkingLevel" in body and body["thinkingLevel"] is not None:
            current["thinkingLevel"] = str(body["thinkingLevel"]).strip().upper()
        if "ollamaUrl" in body and body["ollamaUrl"] is not None:
            current["ollamaUrl"] = str(body["ollamaUrl"]).strip()
        if "autoSyncMinutes" in body and body["autoSyncMinutes"] is not None:
            current["autoSyncMinutes"] = max(1, int(body["autoSyncMinutes"]))
        if "webhookUrl" in body and body["webhookUrl"] is not None:
            current["webhookUrl"] = str(body["webhookUrl"]).strip()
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
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Parâmetros de configuração numéricos inválidos.")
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
    body = await _read_json_body(request)
    user = get_current_user_from_request(request, rt)
    if user is None:
        cfg = {**get_default_config(), "aiProvider": "local", "apiKey": ""}
        return await invoke_ai_analysis(body, cfg, root_dir="", intel_root_dir=rt)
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
        if not isinstance(body, dict):
            body = {}
    except Exception:
        body = {}
    saved = read_user_config(rt, user["id"])
    try:
        merged_cfg = {
            "aiProvider": str(body.get("aiProvider") or saved.get("aiProvider") or "local"),
            "model": str(body.get("model") or saved.get("model") or "gemini-helium"),
            "thinkingLevel": str(body.get("thinkingLevel") or saved.get("thinkingLevel") or "XHIGH").strip().upper(),
            "apiKey": str(body["apiKey"]).strip() if (body.get("apiKey") and str(body["apiKey"]).strip()) else str(saved.get("apiKey") or ""),
            "ollamaUrl": str(body.get("ollamaUrl") or saved.get("ollamaUrl") or "http://localhost:11434"),
            "allowFallback": bool(body["allowFallback"]) if body.get("allowFallback") is not None else bool(saved.get("allowFallback")),
            "rpmLimit": max(1, int(body.get("rpmLimit") or saved.get("rpmLimit") or 5)),
            "tpmLimit": max(1000, int(body.get("tpmLimit") or saved.get("tpmLimit") or 250000)),
            "rpdLimit": max(1, int(body.get("rpdLimit") or saved.get("rpdLimit") or 20)),
        }
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Parâmetros de teste de IA inválidos.")
    return await test_ai_connection(merged_cfg, root_dir=user_quota_root(rt, user["id"]))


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
    except VaultDecryptionError:
        return _decryption_error_response()
    pq_key = f"portfolio_quotes_sync:{user['id']}"
    want_refresh = refresh_quotes == "1"
    effective_refresh = False
    if want_refresh:
        effective_refresh = _get_sync_cooldown_remaining(rt, pq_key) == 0
        if effective_refresh:
            _record_sync_timestamp(rt, pq_key)
    saved_projections = read_user_state(rt, user["id"]).get("projections")
    dash = await compute_portfolio_dashboard(
        rt,
        vault,
        get_user_vault_status(rt, user["id"]),
        refresh_quotes=effective_refresh,
        saved_projections=saved_projections if isinstance(saved_projections, dict) else {},
    )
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
    body = await _read_json_body(request)
    ticker = str(body.get("ticker") or "").strip().upper()
    if not ticker:
        raise HTTPException(status_code=400, detail="Informe o ticker ou nome do ativo.")
    qty = parse_pt_number(body.get("quantity"))
    unit_p = parse_pt_number(body.get("unitPrice"))
    fees_v = parse_pt_number(body.get("fees"))
    if qty is None or qty <= 0:
        raise HTTPException(status_code=400, detail="Quantidade deve ser maior que zero.")
    if unit_p is None or unit_p < 0:
        raise HTTPException(status_code=400, detail="Preço unitário inválido.")
    if fees_v is not None and fees_v < 0:
        raise HTTPException(status_code=400, detail="Taxas não podem ser negativas.")

    tx: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "date": str(body.get("date") or today_brt_iso())[:10],
        "operation": str(body.get("operation") or "compra").lower(),
        "assetClass": str(body.get("assetClass") or "acao").lower(),
        "ticker": ticker,
        "name": str(body.get("name") or ticker).strip(),
        "quantity": round(qty, 10),
        "unitPrice": round(unit_p, 6),
        "fees": round(fees_v or 0.0, 2),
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
    body = await _read_json_body(request)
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
            raw_val = body[num_field]
            if num_field == "manualCurrentValue" and (raw_val is None or str(raw_val).strip() == ""):
                found.pop("manualCurrentValue", None)
                continue
            parsed = parse_pt_number(raw_val)
            if num_field == "quantity":
                if parsed is None or parsed <= 0:
                    raise HTTPException(status_code=400, detail="Quantidade deve ser maior que zero.")
                found[num_field] = round(parsed, 10)
            elif num_field in ("unitPrice", "fees"):
                if parsed is None or parsed < 0:
                    raise HTTPException(status_code=400, detail=f"Valor inválido para {num_field}.")
                found[num_field] = round(parsed, 6 if num_field == "unitPrice" else 2)
            elif parsed is not None:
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
    body = await _read_json_body(request)
    ticker = str(body.get("ticker") or "").strip().upper()
    net_val = parse_pt_number(body.get("netValue"))
    if not ticker or net_val is None or net_val <= 0:
        raise HTTPException(status_code=400, detail="Informe ticker e valor líquido > 0.")
    div = {
        "id": str(uuid.uuid4()),
        "payDate": str(body.get("payDate") or today_brt_iso())[:10],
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

    content = await file.read(MAX_B3_UPLOAD_BYTES + 1)
    if len(content) > MAX_B3_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Arquivo muito grande (limite máximo: 10 MB).")
    filename = file.filename or "b3_export.xlsx"

    stocks_cache = _load_stocks_cache(allow_stale_fallback=True) or read_json_file(_cache_path()) or {}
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

    try:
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
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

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
                "date": fmt_brt_datetime(),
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
    body = await _read_json_body(request)
    contrib = max(0.0, float(parse_pt_number(body.get("contribution")) or 0.0))
    targets = body.get("byClass")
    if isinstance(targets, dict):
        cleaned = {k: max(0.0, float(parse_pt_number(targets.get(k)) or 0.0)) for k in ("acao", "fii", "renda_fixa", "etf", "bdr", "cripto")}
    else:
        cleaned = None
    saved_projections = read_user_state(rt, user["id"]).get("projections")
    dash = await compute_portfolio_dashboard(
        rt,
        vault,
        get_user_vault_status(rt, user["id"]),
        refresh_quotes=False,
        saved_projections=saved_projections if isinstance(saved_projections, dict) else {},
    )
    return compute_rebalancing(dash, contribution_amount=contrib, targets_by_class=cleaned)


@app.post("/api/portfolio/ai-analyze")
async def api_pf_ai_analyze(request: Request):
    user = _require_user(request)
    rt = _runtime_root()
    try:
        vault = read_user_portfolio(rt, user["id"])
    except VaultLockedError:
        return _locked_response()
    except VaultDecryptionError:
        return _decryption_error_response()
    saved_projections = read_user_state(rt, user["id"]).get("projections")
    dash = await compute_portfolio_dashboard(
        rt,
        vault,
        get_user_vault_status(rt, user["id"]),
        refresh_quotes=False,
        saved_projections=saved_projections if isinstance(saved_projections, dict) else {},
    )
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
            "analyzedAt": fmt_brt_datetime(),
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

    llm_res, llm_error = await run_llm_with_quota(
        cfg, web_prompt, root_dir=q_root, max_output_tokens=1100, fallback_output_tokens=400
    )
    llm_used = llm_res is not None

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
        "analyzedAt": fmt_brt_datetime(),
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
    except VaultDecryptionError:
        return _decryption_error_response()
    saved_projections = read_user_state(rt, user["id"]).get("projections")
    dash = await compute_portfolio_dashboard(
        rt,
        vault,
        get_user_vault_status(rt, user["id"]),
        refresh_quotes=False,
        saved_projections=saved_projections if isinstance(saved_projections, dict) else {},
    )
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
