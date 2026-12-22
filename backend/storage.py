from __future__ import annotations

import json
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


def write_server_log(root_dir: str | Path, message: str) -> None:
    try:
        data_dir = ensure_directory(Path(root_dir) / "data")
        log_path = data_dir / "server.log"
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except Exception:
        pass
