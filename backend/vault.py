from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import sys
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from backend.storage import _atomic_write_bytes, _atomic_write_text, ensure_directory

PBKDF2_ITERATIONS = 390_000
_UNLOCKED_KEYS: dict[str, bytes] = {}


class VaultLockedError(RuntimeError):
    """Raised when attempting to access a password-protected vault while locked."""


class VaultDecryptionError(RuntimeError):
    """Raised when encrypted vault data cannot be decrypted with the expected key."""


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_available() -> bool:
    return sys.platform == "win32"


def _dpapi_protect(raw: bytes) -> bytes:
    if not _dpapi_available():
        return raw
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), buf)
    out_blob = _DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "ValuationIA-B3-Vault",
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Falha ao proteger chave com Windows DPAPI.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(protected: bytes) -> bytes:
    if not _dpapi_available():
        return protected
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(protected, len(protected))
    in_blob = _DATA_BLOB(len(protected), buf)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError("Falha ao desproteger chave com Windows DPAPI.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _vault_paths(root_dir: str | Path) -> tuple[Path, Path]:
    data_dir = ensure_directory(Path(root_dir) / "data")
    return data_dir / "portfolio_vault.enc", data_dir / "portfolio_key.dpapi"


def _root_key(root_dir: str | Path) -> str:
    return str(Path(root_dir).resolve())


def _derive_fernet_key(password: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))


def default_vault_data() -> dict[str, Any]:
    return {
        "version": 1,
        "transactions": [],
        "dividends": [],
        "targets": {
            "byClass": {
                "acao": 40.0,
                "fii": 30.0,
                "renda_fixa": 20.0,
                "etf": 5.0,
                "bdr": 5.0,
                "cripto": 0.0,
            }
        },
        "b3Imports": [],
    }


def _normalize_vault_data(data: Any) -> dict[str, Any]:
    base = default_vault_data()
    if not isinstance(data, dict):
        return base
    if isinstance(data.get("transactions"), list):
        base["transactions"] = data["transactions"]
    if isinstance(data.get("dividends"), list):
        base["dividends"] = data["dividends"]
    if isinstance(data.get("b3Imports"), list):
        base["b3Imports"] = data["b3Imports"]
    t = data.get("targets")
    if isinstance(t, dict) and isinstance(t.get("byClass"), dict):
        merged = dict(base["targets"]["byClass"])
        for k, v in t["byClass"].items():
            try:
                merged[str(k)] = max(0.0, float(v))
            except (TypeError, ValueError):
                pass
        base["targets"]["byClass"] = merged
    return base


def _get_or_create_dpapi_key(key_path: Path) -> bytes:
    if key_path.exists():
        protected = key_path.read_bytes()
        return _dpapi_unprotect(protected)
    key = Fernet.generate_key()
    _atomic_write_bytes(key_path, _dpapi_protect(key), chmod_posix=0o600)
    return key


def _read_envelope(vault_path: Path) -> dict[str, Any] | None:
    if not vault_path.exists():
        return None
    try:
        obj = json.loads(vault_path.read_text(encoding="utf-8"))
        if isinstance(obj, dict) and "token" in obj:
            return obj
    except Exception:
        pass
    return None


def get_vault_status(root_dir: str | Path) -> dict[str, Any]:
    vault_path, _ = _vault_paths(root_dir)
    env = _read_envelope(vault_path)
    mode = str(env.get("mode") or "dpapi") if env else "dpapi"
    rk = _root_key(root_dir)
    locked = mode == "password" and rk not in _UNLOCKED_KEYS
    dpapi_label = "Windows DPAPI" if _dpapi_available() else "Chave Local Protegida"
    return {
        "encrypted": True,
        "algorithm": "AES-128-CBC + HMAC-SHA256 (Fernet)",
        "keyProtection": "Senha Mestra (PBKDF2)" if mode == "password" else dpapi_label,
        "mode": mode,
        "locked": locked,
        "hasVaultFile": vault_path.exists(),
    }


def read_vault(root_dir: str | Path) -> dict[str, Any]:
    vault_path, key_path = _vault_paths(root_dir)
    env = _read_envelope(vault_path)
    if env is None:
        return default_vault_data()

    mode = str(env.get("mode") or "dpapi")
    token = str(env["token"]).encode("utf-8")
    if mode == "password":
        rk = _root_key(root_dir)
        key = _UNLOCKED_KEYS.get(rk)
        if key is None:
            raise VaultLockedError("Cofre bloqueado. Digite sua senha mestra.")
    else:
        key = _get_or_create_dpapi_key(key_path)

    raw = Fernet(key).decrypt(token)
    parsed = json.loads(raw.decode("utf-8"))
    return _normalize_vault_data(parsed)


def write_vault(root_dir: str | Path, data: dict[str, Any]) -> None:
    vault_path, key_path = _vault_paths(root_dir)
    existing = _read_envelope(vault_path)
    mode = str(existing.get("mode") or "dpapi") if existing else "dpapi"
    salt_b64 = str(existing.get("salt") or "") if existing else ""

    if mode == "password":
        rk = _root_key(root_dir)
        key = _UNLOCKED_KEYS.get(rk)
        if key is None:
            raise VaultLockedError("Cofre bloqueado. Digite sua senha mestra.")
    else:
        key = _get_or_create_dpapi_key(key_path)
        salt_b64 = ""

    normalized = _normalize_vault_data(data)
    payload_bytes = json.dumps(normalized, ensure_ascii=False).encode("utf-8")
    token = Fernet(key).encrypt(payload_bytes).decode("utf-8")
    envelope = {
        "version": 1,
        "mode": mode,
        "salt": salt_b64,
        "token": token,
    }
    _atomic_write_text(vault_path, json.dumps(envelope, ensure_ascii=False, indent=2))


def unlock_vault(root_dir: str | Path, password: str) -> bool:
    vault_path, _ = _vault_paths(root_dir)
    env = _read_envelope(vault_path)
    if env is None or str(env.get("mode") or "dpapi") != "password":
        return True
    salt_b64 = str(env.get("salt") or "")
    token = str(env["token"]).encode("utf-8")
    try:
        salt = base64.b64decode(salt_b64)
        key = _derive_fernet_key(password, salt)
        Fernet(key).decrypt(token)
        _UNLOCKED_KEYS[_root_key(root_dir)] = key
        return True
    except (InvalidToken, ValueError):
        return False


def lock_vault(root_dir: str | Path) -> None:
    _UNLOCKED_KEYS.pop(_root_key(root_dir), None)


def set_vault_password(root_dir: str | Path, current_password: str, new_password: str) -> dict[str, Any]:
    vault_path, key_path = _vault_paths(root_dir)
    env = _read_envelope(vault_path)
    cur_mode = str(env.get("mode") or "dpapi") if env else "dpapi"
    rk = _root_key(root_dir)

    if cur_mode == "password":
        if not current_password:
            raise ValueError("Informe a senha mestra atual.")
        if not unlock_vault(root_dir, current_password):
            raise ValueError("Senha mestra atual incorreta.")

    data = read_vault(root_dir)
    new_pw = str(new_password or "")

    if new_pw:
        if len(new_pw) < 6:
            raise ValueError("A nova senha mestra deve ter pelo menos 6 caracteres.")
        if len(new_pw) > 128:
            raise ValueError("A nova senha mestra deve ter no máximo 128 caracteres.")
        salt = os.urandom(16)
        new_key = _derive_fernet_key(new_pw, salt)
        payload_bytes = json.dumps(_normalize_vault_data(data), ensure_ascii=False).encode("utf-8")
        token = Fernet(new_key).encrypt(payload_bytes).decode("utf-8")
        envelope = {
            "version": 1,
            "mode": "password",
            "salt": base64.b64encode(salt).decode("ascii"),
            "token": token,
        }
        _atomic_write_text(vault_path, json.dumps(envelope, ensure_ascii=False, indent=2))
        _UNLOCKED_KEYS[rk] = new_key
        # Remove unused DPAPI key file if switching to password mode
        if key_path.exists():
            try:
                key_path.unlink()
            except OSError:
                pass
    else:
        # Switch back to DPAPI mode
        _UNLOCKED_KEYS.pop(rk, None)
        new_key = _get_or_create_dpapi_key(key_path)
        payload_bytes = json.dumps(_normalize_vault_data(data), ensure_ascii=False).encode("utf-8")
        token = Fernet(new_key).encrypt(payload_bytes).decode("utf-8")
        envelope = {
            "version": 1,
            "mode": "dpapi",
            "salt": "",
            "token": token,
        }
        _atomic_write_text(vault_path, json.dumps(envelope, ensure_ascii=False, indent=2))

    return get_vault_status(root_dir)
