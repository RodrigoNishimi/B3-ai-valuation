from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


def ensure_directory(path: str | Path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def read_json_file(path: str | Path, default: Any = None) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    try:
        raw = p.read_text(encoding="utf-8")
        if not raw.strip():
            return default
        return json.loads(raw)
    except Exception:
        return default


def write_json_file(path: str | Path, data: Any) -> Path:
    p = Path(path)
    ensure_directory(p.parent)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    p.write_text(text, encoding="utf-8")
    return p


def get_default_user_state() -> dict[str, Any]:
    return {
        "favorites": ["BBSE3", "PETR4", "ITSA4"],
        "portfolio": ["BBSE3", "ITSA4", "TAEE11"],
        "projections": {},
        "presets": {},
    }


def get_default_config() -> dict[str, Any]:
    return {
        "aiProvider": "local",
        "model": "gemini-helium",
        "thinkingLevel": "XHIGH",
        "apiKey": "",
        "ollamaUrl": "http://localhost:11434",
        "autoSyncMinutes": 30,
        "webhookUrl": "",
        "allowFallback": False,
        "useWebIntel": True,
        "rpmLimit": 5,
        "tpmLimit": 250000,
        "rpdLimit": 20,
        "aiCacheMinutes": 360,
    }


def load_config(root_dir: str | Path) -> dict[str, Any]:
    cfg_path = Path(root_dir) / "data" / "config.json"
    defaults = get_default_config()
    saved = read_json_file(cfg_path, default={})
    if not isinstance(saved, dict):
        return defaults
    merged = {**defaults}
    for key, val in saved.items():
        if val is not None:
            merged[key] = val
    return merged


def save_config(root_dir: str | Path, config: dict[str, Any]) -> Path:
    cfg_path = Path(root_dir) / "data" / "config.json"
    return write_json_file(cfg_path, config)


def mask_api_key(api_key: str) -> str:
    k = str(api_key or "").strip()
    if not k:
        return ""
    if len(k) > 8:
        return f"{k[:4]}...{k[-4:]}"
    return "****"


def resolve_runtime_root(root_dir: str | Path) -> Path:
    env_rt = os.getenv("B3_RUNTIME_DIR", "").strip()
    if env_rt:
        return Path(env_rt).resolve()
    if os.getenv("VERCEL") == "1":
        return Path(tempfile.gettempdir()) / "b3_ai_valuation"
    return Path(root_dir)


def _protect_secret_bytes(raw: bytes) -> bytes:
    if sys.platform != "win32":
        return raw
    try:
        from backend.vault import _dpapi_protect

        return _dpapi_protect(raw)
    except Exception:
        return raw


def _unprotect_secret_bytes(protected: bytes) -> bytes:
    if sys.platform != "win32":
        return protected
    try:
        from backend.vault import _dpapi_unprotect

        return _dpapi_unprotect(protected)
    except Exception:
        return protected


def get_app_secret(root_dir: str | Path) -> bytes:
    env_secret = os.getenv("APP_SECRET_KEY", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")

    rt_root = resolve_runtime_root(root_dir)
    secret_path = ensure_directory(rt_root / "data") / "app_secret.key"
    if secret_path.exists():
        stored = secret_path.read_bytes()
        unprot = _unprotect_secret_bytes(stored)
        if unprot:
            return unprot
    new_secret = secrets.token_urlsafe(32).encode("ascii")
    secret_path.write_bytes(_protect_secret_bytes(new_secret))
    return new_secret


def write_server_log(root_dir: str | Path, message: str) -> None:
    try:
        data_dir = ensure_directory(Path(root_dir) / "data")
        log_path = data_dir / "server.log"
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except Exception:
        pass
