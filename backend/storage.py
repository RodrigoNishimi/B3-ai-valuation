from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from backend.time_utils import now_brt

_logger = logging.getLogger("b3.server")

_KNOWN_PLACEHOLDER_SECRETS = {
    "troque-por-uma-chave-aleatoria-longa-e-secreta",
    "changeme",
    "secret",
    "password",
    "test",
}
_SECRET_SCRUB_PATTERNS = (
    re.compile(r"AIza[A-Za-z0-9_-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{10,}"),
    re.compile(r"gsk_[A-Za-z0-9_-]{10,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"postgres(?:ql)?://[^\s\"'<>]+"),
)


def scrub_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    out = str(text or "")
    for sec in extra_secrets:
        s = str(sec or "").strip()
        if len(s) >= 6:
            out = out.replace(s, "[REDACTED]")
    for pat in _SECRET_SCRUB_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


def ensure_directory(path: str | Path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _atomic_write_text(path: Path, text: str) -> Path:
    ensure_directory(path.parent)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)
    return path


def _atomic_write_bytes(path: Path, data: bytes, chmod_posix: int | None = None) -> Path:
    ensure_directory(path.parent)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    if chmod_posix is not None and sys.platform != "win32":
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, chmod_posix)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    else:
        tmp_path.write_bytes(data)
    os.replace(tmp_path, path)
    return path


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
    text = json.dumps(data, ensure_ascii=False, indent=2)
    return _atomic_write_text(p, text)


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


def mask_api_key(api_key: str) -> str:
    k = str(api_key or "").strip()
    if not k:
        return ""
    if len(k) >= 12:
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
    except Exception as exc:
        raise RuntimeError(f"Falha ao proteger app_secret.key via DPAPI: {exc}") from exc


def _unprotect_secret_bytes(protected: bytes) -> bytes:
    if sys.platform != "win32":
        return protected
    try:
        from backend.vault import _dpapi_unprotect

        return _dpapi_unprotect(protected)
    except Exception as exc:
        raise RuntimeError(f"Falha ao descriptografar app_secret.key via DPAPI: {exc}") from exc


def get_app_secret(root_dir: str | Path) -> bytes:
    env_secret = os.getenv("APP_SECRET_KEY", "").strip()
    if env_secret:
        secret_bytes = env_secret.encode("utf-8")
        if env_secret.lower() in _KNOWN_PLACEHOLDER_SECRETS or len(secret_bytes) < 16:
            raise RuntimeError(
                "APP_SECRET_KEY deve ter pelo menos 16 bytes e não pode usar valor de exemplo."
            )
        if len(secret_bytes) < 32:
            _logger.warning(
                "APP_SECRET_KEY possui menos de 32 bytes; recomenda-se rotacionar para >= 32 bytes aleatórios."
            )
        return secret_bytes

    db_url = os.getenv("DATABASE_URL", "").strip().lower()
    if os.getenv("VERCEL") == "1" or db_url.startswith(("postgres://", "postgresql://")):
        raise RuntimeError(
            "APP_SECRET_KEY é obrigatório em ambiente de nuvem (Vercel/PostgreSQL)."
        )

    rt_root = resolve_runtime_root(root_dir)
    secret_path = ensure_directory(rt_root / "data") / "app_secret.key"
    if secret_path.exists():
        stored = secret_path.read_bytes()
        unprot = _unprotect_secret_bytes(stored)
        if unprot:
            return unprot
    new_secret = secrets.token_urlsafe(32).encode("ascii")
    _atomic_write_bytes(secret_path, _protect_secret_bytes(new_secret), chmod_posix=0o600)
    return new_secret


def write_server_log(root_dir: str | Path, message: str) -> None:
    stamp = now_brt().strftime("%Y-%m-%d %H:%M:%S")
    safe_msg = scrub_secrets(message)
    if os.getenv("VERCEL") == "1":
        _logger.info("[%s] %s", stamp, safe_msg)
        return
    try:
        data_dir = ensure_directory(Path(root_dir) / "data")
        log_path = data_dir / "server.log"
        if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
            # Keep the trailing ~512 KB to avoid unbounded log growth
            raw = log_path.read_bytes()[-512 * 1024 :]
            nl = raw.find(b"\n")
            if nl != -1:
                raw = raw[nl + 1 :]
            _atomic_write_bytes(log_path, raw)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {safe_msg}\n")
    except Exception:
        pass
