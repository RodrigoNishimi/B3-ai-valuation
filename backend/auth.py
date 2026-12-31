from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import Request, Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.database import (
    User,
    UserConfig,
    UserPortfolio,
    UserState,
    get_database_url,
    get_session,
    get_storage_backend_label,
    is_postgres_url,
)
from backend.storage import get_app_secret, get_default_config, read_json_file
from backend.time_utils import now_utc, sanitize_http_url
from backend.vault import (
    VaultDecryptionError,
    VaultLockedError,
    _derive_fernet_key,
    _normalize_vault_data,
    default_vault_data,
    read_vault,
)

SESSION_COOKIE_NAME = "b3_session"
OAUTH_STATE_COOKIE_NAME = "b3_oauth_state"
OAUTH_ONLY_PW_MARKER = "!oauth_only"
SESSION_TTL_SECONDS = 14 * 86400
OAUTH_STATE_TTL_SECONDS = 600
GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
PASSWORD_HASH_ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
MAX_VAULT_PAYLOAD_BYTES = 2 * 1024 * 1024  # 2 MB
VAULT_UNLOCK_IDLE_TTL_SECONDS = 1800  # 30 min
_EMAIL_RE = re.compile(r"^[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+\.[^@\s\x00-\x1f\x7f]{2,}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SAFE_HOST_RE = re.compile(r"^[a-zA-Z0-9._:-]+$")
_COMMON_PASSWORDS = {
    "12345678",
    "123456789",
    "1234567890",
    "password",
    "password1",
    "qwerty123",
    "senha123",
    "admin123",
    "abcdef12",
    "11111111",
}
_USER_UNLOCKED_KEYS: dict[tuple[str, str], tuple[bytes, float]] = {}
_DUMMY_PW_SALT = b"b3-dummy-salt-00"
_utcnow = now_utc


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(val: str) -> bytes:
    pad = "=" * (-len(val) % 4)
    return base64.urlsafe_b64decode((val + pad).encode("ascii"))


def _empty_user_state() -> dict[str, Any]:
    return {"favorites": [], "portfolio": [], "projections": {}, "presets": {}}


def _derive_hkdf_bytes(
    root_dir: str | Path,
    info: bytes,
    salt: bytes | None = None,
    length: int = 32,
) -> bytes:
    secret = get_app_secret(root_dir)
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=salt,
        info=info,
    )
    return hkdf.derive(secret)


def _derive_server_user_key_v1(root_dir: str | Path, user_id: str, salt: bytes, purpose: str = "vault") -> bytes:
    """Legacy SHA-256 derivation kept solely for backward-compatible decryption of existing v1 rows."""
    secret = get_app_secret(root_dir)
    digest = hashlib.sha256(secret + b":" + purpose.encode("ascii") + b":" + user_id.encode("utf-8") + b":" + salt).digest()
    return base64.urlsafe_b64encode(digest)


def _derive_server_user_key_v2(root_dir: str | Path, user_id: str, salt: bytes, purpose: str = "vault") -> bytes:
    info = f"b3-{purpose}-v2:{user_id}".encode("utf-8")
    digest = _derive_hkdf_bytes(root_dir, info=info, salt=salt, length=32)
    return base64.urlsafe_b64encode(digest)


def _derive_server_user_key(root_dir: str | Path, user_id: str, salt: bytes, purpose: str = "vault") -> bytes:
    return _derive_server_user_key_v2(root_dir, user_id, salt, purpose=purpose)


def _get_unlocked_key(root_dir: str | Path, user_id: str) -> bytes | None:
    mk = _memory_key(root_dir, user_id)
    entry = _USER_UNLOCKED_KEYS.get(mk)
    if entry is None:
        return None
    key, last_ts = entry
    now = time.time()
    if (now - last_ts) > VAULT_UNLOCK_IDLE_TTL_SECONDS:
        _USER_UNLOCKED_KEYS.pop(mk, None)
        return None
    _USER_UNLOCKED_KEYS[mk] = (key, now)
    return key


def _set_unlocked_key(root_dir: str | Path, user_id: str, key: bytes) -> None:
    _USER_UNLOCKED_KEYS[_memory_key(root_dir, user_id)] = (key, time.time())


def _validate_new_password(password: str, label: str = "A senha") -> str:
    raw_pw = str(password or "")
    if _CTRL_RE.search(raw_pw):
        raise ValueError(f"{label} contém caracteres inválidos.")
    if not raw_pw.strip():
        raise ValueError(f"{label} não pode ser vazia ou apenas espaços.")
    if len(raw_pw) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"{label} deve ter pelo menos {MIN_PASSWORD_LENGTH} caracteres.")
    if len(raw_pw) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"{label} deve ter no máximo {MAX_PASSWORD_LENGTH} caracteres.")
    if raw_pw.strip().lower() in _COMMON_PASSWORDS:
        raise ValueError(f"{label} é muito comum. Escolha uma senha mais forte.")
    return raw_pw


def _serialize_user(user: User) -> dict[str, Any]:
    created_iso = user.created_at.isoformat() if user.created_at else None
    has_pw = bool(user.password_hash and user.password_hash != OAUTH_ONLY_PW_MARKER)
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "avatarUrl": user.avatar_url or "",
        "hasGoogle": bool(user.google_sub),
        "hasPassword": has_pw,
        "authProvider": user.auth_provider or "local",
        "tokenVersion": int(user.token_version or 1),
        "createdAt": created_iso,
    }


def _memory_key(root_dir: str | Path, user_id: str) -> tuple[str, str]:
    return (get_database_url(root_dir), user_id)


# ===== Password Hashing =====
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_HASH_ITERATIONS}${_b64url_encode(salt)}${_b64url_encode(dk)}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash or stored_hash == OAUTH_ONLY_PW_MARKER:
        return False
    try:
        algo, iters_s, salt_s, hash_s = str(stored_hash or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        salt = _b64url_decode(salt_s)
        expected = _b64url_decode(hash_s)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


# ===== Signed Stateless Session Cookies =====
def create_session_token(
    root_dir: str | Path,
    user_id: str,
    token_version: int = 1,
    ttl_seconds: int = SESSION_TTL_SECONDS,
) -> str:
    payload = {
        "uid": str(user_id),
        "tv": int(token_version),
        "exp": int(time.time()) + int(ttl_seconds),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    body = _b64url_encode(raw)
    sess_key = _derive_hkdf_bytes(root_dir, info=b"b3-session-hmac-v2")
    sig = hmac.new(sess_key, body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(sig)}"


def verify_session_token(root_dir: str | Path, token: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    try:
        body, sig_b64 = token.split(".", 1)
        sess_key = _derive_hkdf_bytes(root_dir, info=b"b3-session-hmac-v2")
        expected_sig = hmac.new(sess_key, body.encode("ascii"), hashlib.sha256).digest()
        provided_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, provided_sig):
            return None
        payload = json.loads(_b64url_decode(body).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp") or 0) <= int(time.time()):
            return None
        if not payload.get("uid"):
            return None
        return payload
    except Exception:
        return None


def _is_https_request(request: Request) -> bool:
    env_flag = os.getenv("COOKIE_SECURE", "").strip().lower()
    if env_flag in ("1", "true", "yes"):
        return True
    if env_flag in ("0", "false", "no"):
        return False
    xf_proto = str(request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if xf_proto == "https":
        return True
    return str(request.url.scheme).lower() == "https"


def set_session_cookie(response: Response, request: Request, root_dir: str | Path, user: dict[str, Any]) -> None:
    token = create_session_token(root_dir, user["id"], int(user.get("tokenVersion") or 1))
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
        secure=_is_https_request(request),
    )


def clear_session_cookie(response: Response, request: Request | None = None) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request) if request is not None else False,
    )


# ===== Google OAuth 2.0 Helpers =====
def get_google_oauth_config() -> dict[str, Any]:
    cid = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    csec = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    return {
        "enabled": bool(cid and csec),
        "clientId": cid,
        "clientSecret": csec,
    }


def build_public_base_url(request: Request) -> str:
    env_base = os.getenv("APP_BASE_URL", "").strip().rstrip("/")
    if env_base:
        return env_base
    trust_proxy = os.getenv("VERCEL") == "1" or os.getenv("TRUST_PROXY_HEADERS") == "1"
    if trust_proxy:
        xf_proto = str(request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        raw_scheme = xf_proto or str(request.url.scheme or "http").lower()
        xf_host = str(request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        raw_host = xf_host or str(request.headers.get("host") or request.url.netloc).strip()
    else:
        raw_scheme = str(request.url.scheme or "http").lower()
        raw_host = str(request.headers.get("host") or request.url.netloc).strip()
    scheme = raw_scheme if raw_scheme in ("http", "https") else "https"
    host = raw_host if _SAFE_HOST_RE.fullmatch(raw_host) else str(request.url.netloc).strip()
    return f"{scheme}://{host}"


def create_oauth_state(root_dir: str | Path, import_local: bool = False) -> str:
    payload = {
        "nonce": secrets.token_urlsafe(16),
        "imp": 1 if import_local else 0,
        "exp": int(time.time()) + OAUTH_STATE_TTL_SECONDS,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    body = _b64url_encode(raw)
    oauth_key = _derive_hkdf_bytes(root_dir, info=b"b3-oauth-state-v2")
    sig = hmac.new(oauth_key, b"oauth:" + body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(sig)}"


def verify_oauth_state(root_dir: str | Path, state_token: str) -> dict[str, Any] | None:
    if not state_token or "." not in state_token:
        return None
    try:
        body, sig_b64 = state_token.split(".", 1)
        oauth_key = _derive_hkdf_bytes(root_dir, info=b"b3-oauth-state-v2")
        expected = hmac.new(oauth_key, b"oauth:" + body.encode("ascii"), hashlib.sha256).digest()
        provided = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected, provided):
            return None
        payload = json.loads(_b64url_decode(body).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp") or 0) <= int(time.time()):
            return None
        if not payload.get("nonce"):
            return None
        return payload
    except Exception:
        return None


def set_oauth_state_cookie(response: Response, request: Request, state_token: str) -> None:
    response.set_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        value=state_token,
        max_age=OAUTH_STATE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
        secure=_is_https_request(request),
    )


def clear_oauth_state_cookie(response: Response, request: Request | None = None) -> None:
    response.delete_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request) if request is not None else False,
    )


def build_google_authorize_url(client_id: str, redirect_uri: str, state: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTHORIZE_URL}?{urlencode(params)}"


async def exchange_google_code_for_userinfo(code: str, redirect_uri: str) -> dict[str, Any]:
    cfg = get_google_oauth_config()
    if not cfg["enabled"]:
        raise ValueError("Google OAuth não configurado.")
    async with httpx.AsyncClient(timeout=15.0) as client:
        tok_resp = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": cfg["clientId"],
                "client_secret": cfg["clientSecret"],
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        if tok_resp.status_code != 200:
            raise ValueError(f"Falha ao obter token do Google (HTTP {tok_resp.status_code}).")
        tok_data = tok_resp.json()
        access_token = str(tok_data.get("access_token") or "").strip()
        if not access_token:
            raise ValueError("Token de acesso do Google ausente.")

        ui_resp = await client.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        if ui_resp.status_code != 200:
            raise ValueError(f"Falha ao obter perfil do Google (HTTP {ui_resp.status_code}).")
        info = ui_resp.json()

    sub = str(info.get("sub") or "").strip()
    email = str(info.get("email") or "").strip().lower()
    email_verified = info.get("email_verified")
    if not sub or not email or email_verified is not True:
        raise ValueError("Conta Google sem e-mail verificado.")
    name = str(info.get("name") or email.split("@")[0]).strip()[:120]
    picture = sanitize_http_url(str(info.get("picture") or ""))[:512]
    return {"sub": sub, "email": email, "name": name, "picture": picture}


# ===== Legacy Local Vault Detection & User Count =====
def get_user_count(root_dir: str | Path) -> int:
    with get_session(root_dir) as session:
        return int(session.scalar(select(func.count(User.id))) or 0)


def has_legacy_local_vault(root_dir: str | Path, legacy_root_dir: str | Path | None = None) -> bool:
    if os.getenv("VERCEL") == "1":
        return False
    if is_postgres_url(get_database_url(root_dir)):
        return False
    check_root = Path(legacy_root_dir) if legacy_root_dir is not None else Path(root_dir)
    if get_user_count(root_dir) > 0:
        return False
    return (check_root / "data" / "portfolio_vault.enc").exists()


def _load_legacy_import_bundle(
    root_dir: str | Path,
    legacy_root_dir: str | Path | None,
    import_local_data: bool,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], bool, str]:
    initial_portfolio = default_vault_data()
    initial_state = _empty_user_state()
    initial_config = get_default_config()
    legacy_imported = False
    legacy_note = ""

    if import_local_data and has_legacy_local_vault(root_dir, legacy_root_dir=legacy_root_dir):
        src_root = Path(legacy_root_dir) if legacy_root_dir is not None else Path(root_dir)
        try:
            initial_portfolio = _normalize_vault_data(read_vault(src_root))
            legacy_imported = True
        except VaultLockedError:
            legacy_note = "Cofre local legado estava bloqueado por senha e não foi importado automaticamente."
        except Exception:
            legacy_note = "Não foi possível ler o cofre local legado; conta criada com carteira vazia."

        legacy_state_path = src_root / "data" / "user_state.json"
        if legacy_state_path.exists():
            ls = read_json_file(legacy_state_path)
            if isinstance(ls, dict):
                initial_state = {
                    "favorites": ls.get("favorites") if isinstance(ls.get("favorites"), list) else [],
                    "portfolio": ls.get("portfolio") if isinstance(ls.get("portfolio"), list) else [],
                    "projections": ls.get("projections") if isinstance(ls.get("projections"), dict) else {},
                    "presets": ls.get("presets") if isinstance(ls.get("presets"), dict) else {},
                }

        legacy_cfg_path = src_root / "data" / "config.json"
        if legacy_cfg_path.exists():
            lc = read_json_file(legacy_cfg_path)
            if isinstance(lc, dict):
                merged = get_default_config()
                for k, v in lc.items():
                    if v is not None:
                        merged[k] = v
                initial_config = merged

    return initial_portfolio, initial_state, initial_config, legacy_imported, legacy_note


def _encrypt_server_vault_payload(root_dir: str | Path, user_id: str, salt: bytes, payload_bytes: bytes) -> str:
    p_key = _derive_server_user_key_v2(root_dir, user_id, salt, purpose="vault")
    return "v2:" + Fernet(p_key).encrypt(payload_bytes).decode("utf-8")


def _create_initial_user_records(
    session: Any,
    root_dir: str | Path,
    user_id: str,
    initial_portfolio: dict[str, Any],
    initial_state: dict[str, Any],
    initial_config: dict[str, Any],
) -> None:
    p_salt = os.urandom(16)
    p_bytes = json.dumps(_normalize_vault_data(initial_portfolio), ensure_ascii=False).encode("utf-8")
    p_token = _encrypt_server_vault_payload(root_dir, user_id, p_salt, p_bytes)
    session.add(
        UserPortfolio(
            user_id=user_id,
            vault_mode="server",
            vault_salt=base64.b64encode(p_salt).decode("ascii"),
            encrypted_payload=p_token,
            updated_at=_utcnow(),
        )
    )
    session.add(
        UserState(
            user_id=user_id,
            state_json=json.dumps(initial_state, ensure_ascii=False),
            updated_at=_utcnow(),
        )
    )
    cfg_to_store = _prepare_config_for_storage(root_dir, user_id, initial_config)
    session.add(
        UserConfig(
            user_id=user_id,
            config_json=json.dumps(cfg_to_store, ensure_ascii=False),
            updated_at=_utcnow(),
        )
    )


# ===== User Account CRUD =====
def register_user(
    root_dir: str | Path,
    name: str,
    email: str,
    password: str,
    import_local_data: bool = False,
    legacy_root_dir: str | Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    clean_name = str(name or "").strip()
    clean_email = str(email or "").strip().lower()
    raw_pw = str(password or "")

    if len(clean_name) < 2 or _CTRL_RE.search(clean_name):
        raise ValueError("Informe seu nome (mínimo 2 caracteres válidos).")
    if not clean_email or len(clean_email) > 254 or _CTRL_RE.search(clean_email) or not _EMAIL_RE.match(clean_email):
        raise ValueError("Informe um e-mail válido.")
    _validate_new_password(raw_pw, "A senha")

    user_id = str(uuid.uuid4())
    initial_portfolio, initial_state, initial_config, legacy_imported, legacy_note = _load_legacy_import_bundle(
        root_dir, legacy_root_dir, import_local_data
    )

    try:
        with get_session(root_dir) as session:
            existing = session.scalar(select(User).where(User.email == clean_email))
            if existing is not None:
                raise FileExistsError("Este e-mail já está cadastrado.")

            user = User(
                id=user_id,
                email=clean_email,
                name=clean_name[:120],
                password_hash=hash_password(raw_pw),
                token_version=1,
                created_at=_utcnow(),
            )
            session.add(user)
            session.flush()
            _create_initial_user_records(session, root_dir, user_id, initial_portfolio, initial_state, initial_config)
            session.commit()
            serialized = _serialize_user(user)
    except IntegrityError as exc:
        raise FileExistsError("Este e-mail já está cadastrado.") from exc

    return serialized, {"legacyImported": legacy_imported, "legacyNote": legacy_note}


def authenticate_user(root_dir: str | Path, email: str, password: str) -> dict[str, Any] | None:
    clean_email = str(email or "").strip().lower()
    raw_pw = str(password or "")
    if not clean_email or len(clean_email) > 254 or _CTRL_RE.search(clean_email):
        return None
    if not raw_pw or len(raw_pw) > MAX_PASSWORD_LENGTH or _CTRL_RE.search(raw_pw):
        return None
    with get_session(root_dir) as session:
        user = session.scalar(select(User).where(User.email == clean_email))
        if user is None or not user.password_hash or user.password_hash == OAUTH_ONLY_PW_MARKER:
            # Equalize response timing to reduce email/provider enumeration
            hashlib.pbkdf2_hmac("sha256", raw_pw.encode("utf-8"), _DUMMY_PW_SALT, PASSWORD_HASH_ITERATIONS)
            return None
        if not verify_password(raw_pw, user.password_hash):
            return None
        return _serialize_user(user)


def get_current_user_from_request(request: Request, root_dir: str | Path) -> dict[str, Any] | None:
    token = request.cookies.get(SESSION_COOKIE_NAME) or ""
    payload = verify_session_token(root_dir, token)
    if not payload:
        return None
    uid = str(payload["uid"])
    tv = int(payload.get("tv") or 1)
    with get_session(root_dir) as session:
        user = session.get(User, uid)
        if user is None or int(user.token_version or 1) != tv:
            return None
        return _serialize_user(user)


def revoke_user_sessions(root_dir: str | Path, user_id: str) -> None:
    lock_user_vault(root_dir, user_id)
    with get_session(root_dir) as session:
        user = session.get(User, user_id)
        if user is not None:
            user.token_version = int(user.token_version or 1) + 1
            session.commit()


def update_user_profile(root_dir: str | Path, user_id: str, name: str) -> dict[str, Any]:
    clean_name = str(name or "").strip()
    if len(clean_name) < 2 or _CTRL_RE.search(clean_name):
        raise ValueError("Informe seu nome (mínimo 2 caracteres válidos).")
    with get_session(root_dir) as session:
        user = session.get(User, user_id)
        if user is None:
            raise ValueError("Usuário não encontrado.")
        user.name = clean_name[:120]
        session.commit()
        return _serialize_user(user)


def change_user_password(root_dir: str | Path, user_id: str, current_password: str, new_password: str) -> dict[str, Any]:
    new_pw = _validate_new_password(new_password, "A nova senha")
    with get_session(root_dir) as session:
        user = session.get(User, user_id)
        if user is None:
            raise ValueError("Usuário não encontrado.")
        has_local_pw = bool(user.password_hash and user.password_hash != OAUTH_ONLY_PW_MARKER)
        if has_local_pw and not verify_password(str(current_password or ""), user.password_hash):
            raise ValueError("Senha atual incorreta.")
        user.password_hash = hash_password(new_pw)
        if user.google_sub:
            user.auth_provider = "both"
        user.token_version = int(user.token_version or 1) + 1
        session.commit()
        return _serialize_user(user)


def _apply_safe_google_link(root_dir: str | Path, user: User, clean_sub: str, clean_pic: str) -> None:
    """Safely link a verified Google identity and neutralize unverified local passwords (Pre-ATO mitigation)."""
    if user.google_sub and user.google_sub != clean_sub:
        raise ValueError("Este e-mail já está vinculado a outra conta Google.")
    user.google_sub = clean_sub
    if clean_pic:
        user.avatar_url = clean_pic
    user.password_hash = OAUTH_ONLY_PW_MARKER
    user.auth_provider = "google"
    user.token_version = int(user.token_version or 1) + 1
    lock_user_vault(root_dir, user.id)


def login_or_register_google_user(
    root_dir: str | Path,
    sub: str,
    email: str,
    name: str,
    picture: str = "",
    import_local_data: bool = False,
    legacy_root_dir: str | Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    clean_sub = str(sub or "").strip()
    clean_email = str(email or "").strip().lower()
    clean_name = _CTRL_RE.sub("", str(name or "").strip())[:120] or clean_email.split("@")[0]
    clean_pic = sanitize_http_url(str(picture or ""), https_only=True)[:512]
    if not clean_sub or not clean_email or len(clean_email) > 254 or not _EMAIL_RE.match(clean_email):
        raise ValueError("Dados da conta Google inválidos.")

    # Check if user already exists (by google_sub first, then verified email)
    with get_session(root_dir) as session:
        by_sub = session.scalar(select(User).where(User.google_sub == clean_sub))
        if by_sub is not None:
            if clean_pic and by_sub.avatar_url != clean_pic:
                by_sub.avatar_url = clean_pic
            if not by_sub.name and clean_name:
                by_sub.name = clean_name
            session.commit()
            return _serialize_user(by_sub), {"created": False, "linked": False, "legacyImported": False, "legacyNote": ""}

        by_email = session.scalar(select(User).where(User.email == clean_email))
        if by_email is not None:
            _apply_safe_google_link(root_dir, by_email, clean_sub, clean_pic)
            session.commit()
            return _serialize_user(by_email), {"created": False, "linked": True, "legacyImported": False, "legacyNote": ""}

    # New Google user: optionally import legacy local vault if first account
    user_id = str(uuid.uuid4())
    initial_portfolio, initial_state, initial_config, legacy_imported, legacy_note = _load_legacy_import_bundle(
        root_dir, legacy_root_dir, import_local_data
    )

    try:
        with get_session(root_dir) as session:
            user = User(
                id=user_id,
                email=clean_email,
                name=clean_name,
                password_hash=OAUTH_ONLY_PW_MARKER,
                google_sub=clean_sub,
                avatar_url=clean_pic or None,
                auth_provider="google",
                token_version=1,
                created_at=_utcnow(),
            )
            session.add(user)
            session.flush()
            _create_initial_user_records(session, root_dir, user_id, initial_portfolio, initial_state, initial_config)
            session.commit()
            return _serialize_user(user), {"created": True, "linked": False, "legacyImported": legacy_imported, "legacyNote": legacy_note}
    except IntegrityError:
        with get_session(root_dir) as session:
            by_sub = session.scalar(select(User).where(User.google_sub == clean_sub))
            if by_sub is not None:
                return _serialize_user(by_sub), {"created": False, "linked": False, "legacyImported": False, "legacyNote": ""}
            existing = session.scalar(select(User).where(User.email == clean_email))
            if existing is not None:
                _apply_safe_google_link(root_dir, existing, clean_sub, clean_pic)
                session.commit()
                return _serialize_user(existing), {"created": False, "linked": True, "legacyImported": False, "legacyNote": ""}
        raise


# ===== Per-User Encrypted Portfolio Vault =====
def get_user_vault_status(root_dir: str | Path, user_id: str) -> dict[str, Any]:
    with get_session(root_dir) as session:
        row = session.get(UserPortfolio, user_id)
        mode = str(row.vault_mode or "server") if row else "server"
    locked = mode == "password" and _get_unlocked_key(root_dir, user_id) is None
    return {
        "encrypted": True,
        "algorithm": "AES-128-CBC + HMAC-SHA256 (Fernet)",
        "keyProtection": "Senha Mestra Secundária (PBKDF2)" if mode == "password" else "Chave Criptográfica por Usuário (HKDF + AES/Fernet)",
        "mode": mode,
        "locked": locked,
        "hasVaultFile": row is not None,
        "storageBackend": get_storage_backend_label(root_dir),
    }


def read_user_portfolio(root_dir: str | Path, user_id: str) -> dict[str, Any]:
    with get_session(root_dir) as session:
        row = session.get(UserPortfolio, user_id)
        if row is None:
            return default_vault_data()
        mode = str(row.vault_mode or "server")
        salt_b64 = str(row.vault_salt or "")
        stored_payload = str(row.encrypted_payload)

    if mode == "password":
        key = _get_unlocked_key(root_dir, user_id)
        if key is None:
            raise VaultLockedError("Cofre bloqueado. Digite sua senha mestra secundária.")
        token = stored_payload.encode("utf-8")
    else:
        salt = base64.b64decode(salt_b64) if salt_b64 else b""
        if stored_payload.startswith("v2:"):
            key = _derive_server_user_key_v2(root_dir, user_id, salt, purpose="vault")
            token = stored_payload[3:].encode("utf-8")
        else:
            key = _derive_server_user_key_v1(root_dir, user_id, salt, purpose="vault")
            token = stored_payload.encode("utf-8")

    try:
        raw = Fernet(key).decrypt(token)
        parsed = json.loads(raw.decode("utf-8"))
        return _normalize_vault_data(parsed)
    except InvalidToken as exc:
        if mode == "password":
            raise VaultLockedError("Chave do cofre inválida. Desbloqueie novamente.") from exc
        raise VaultDecryptionError(
            "Não foi possível descriptografar sua carteira na nuvem. Verifique a configuração de segurança (APP_SECRET_KEY)."
        ) from exc


def write_user_portfolio(root_dir: str | Path, user_id: str, data: dict[str, Any]) -> None:
    normalized = _normalize_vault_data(data)
    payload_bytes = json.dumps(normalized, ensure_ascii=False).encode("utf-8")
    if len(payload_bytes) > MAX_VAULT_PAYLOAD_BYTES:
        raise ValueError("Carteira excede o limite máximo de armazenamento (2 MB).")

    with get_session(root_dir) as session:
        row = session.get(UserPortfolio, user_id)
        mode = str(row.vault_mode or "server") if row else "server"
        if mode == "password":
            key = _get_unlocked_key(root_dir, user_id)
            if key is None:
                raise VaultLockedError("Cofre bloqueado. Digite sua senha mestra secundária.")
            salt_b64 = str(row.vault_salt or "")
            token = Fernet(key).encrypt(payload_bytes).decode("utf-8")
        else:
            if row and row.vault_salt:
                salt_b64 = row.vault_salt
                salt = base64.b64decode(salt_b64)
            else:
                salt = os.urandom(16)
                salt_b64 = base64.b64encode(salt).decode("ascii")
            token = _encrypt_server_vault_payload(root_dir, user_id, salt, payload_bytes)
        if row is None:
            row = UserPortfolio(
                user_id=user_id,
                vault_mode=mode,
                vault_salt=salt_b64,
                encrypted_payload=token,
                updated_at=_utcnow(),
            )
            session.add(row)
        else:
            row.vault_mode = mode
            row.vault_salt = salt_b64
            row.encrypted_payload = token
            row.updated_at = _utcnow()
        session.commit()


def unlock_user_vault(root_dir: str | Path, user_id: str, password: str) -> bool:
    if not password or len(str(password)) > MAX_PASSWORD_LENGTH:
        return False
    with get_session(root_dir) as session:
        row = session.get(UserPortfolio, user_id)
        if row is None or str(row.vault_mode or "server") != "password":
            return True
        salt_b64 = str(row.vault_salt or "")
        token = str(row.encrypted_payload).encode("utf-8")
    try:
        salt = base64.b64decode(salt_b64)
        key = _derive_fernet_key(password, salt)
        Fernet(key).decrypt(token)
        _set_unlocked_key(root_dir, user_id, key)
        return True
    except (InvalidToken, ValueError):
        return False


def lock_user_vault(root_dir: str | Path, user_id: str) -> None:
    _USER_UNLOCKED_KEYS.pop(_memory_key(root_dir, user_id), None)


def set_user_vault_password(root_dir: str | Path, user_id: str, current_password: str, new_password: str) -> dict[str, Any]:
    with get_session(root_dir) as session:
        row = session.get(UserPortfolio, user_id)
        cur_mode = str(row.vault_mode or "server") if row else "server"

    if cur_mode == "password":
        if not current_password:
            raise ValueError("Informe a senha mestra atual do cofre.")
        if not unlock_user_vault(root_dir, user_id, current_password):
            raise ValueError("Senha mestra atual do cofre incorreta.")

    data = read_user_portfolio(root_dir, user_id)
    new_pw = str(new_password or "")
    payload_bytes = json.dumps(_normalize_vault_data(data), ensure_ascii=False).encode("utf-8")

    if new_pw:
        if os.getenv("VERCEL") == "1":
            raise ValueError("Senha secundária do cofre local não está disponível na nuvem.")
        _validate_new_password(new_pw, "A nova senha mestra")
        salt = os.urandom(16)
        new_key = _derive_fernet_key(new_pw, salt)
        new_mode = "password"
        salt_b64 = base64.b64encode(salt).decode("ascii")
        _set_unlocked_key(root_dir, user_id, new_key)
        token = Fernet(new_key).encrypt(payload_bytes).decode("utf-8")
    else:
        lock_user_vault(root_dir, user_id)
        salt = os.urandom(16)
        new_mode = "server"
        salt_b64 = base64.b64encode(salt).decode("ascii")
        token = _encrypt_server_vault_payload(root_dir, user_id, salt, payload_bytes)
    with get_session(root_dir) as session:
        row = session.get(UserPortfolio, user_id)
        if row is None:
            session.add(
                UserPortfolio(
                    user_id=user_id,
                    vault_mode=new_mode,
                    vault_salt=salt_b64,
                    encrypted_payload=token,
                    updated_at=_utcnow(),
                )
            )
        else:
            row.vault_mode = new_mode
            row.vault_salt = salt_b64
            row.encrypted_payload = token
            row.updated_at = _utcnow()
        session.commit()
    return get_user_vault_status(root_dir, user_id)


def read_user_dashboard_bundle(root_dir: str | Path, user_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Load UserPortfolio + vault status + saved projections in ONE DB session."""
    with get_session(root_dir) as session:
        pf_row = session.get(UserPortfolio, user_id)
        st_row = session.get(UserState, user_id)

    mode = str(pf_row.vault_mode or "server") if pf_row else "server"
    locked = mode == "password" and _get_unlocked_key(root_dir, user_id) is None
    vault_status = {
        "encrypted": True,
        "algorithm": "AES-128-CBC + HMAC-SHA256 (Fernet)",
        "keyProtection": "Senha Mestra Secundária (PBKDF2)" if mode == "password" else "Chave Criptográfica por Usuário (HKDF + AES/Fernet)",
        "mode": mode,
        "locked": locked,
        "hasVaultFile": pf_row is not None,
        "storageBackend": get_storage_backend_label(root_dir),
    }

    if pf_row is None:
        vault_data = default_vault_data()
    elif mode == "password":
        key = _get_unlocked_key(root_dir, user_id)
        if key is None:
            raise VaultLockedError("Cofre bloqueado. Digite sua senha mestra secundária.")
        try:
            raw = Fernet(key).decrypt(str(pf_row.encrypted_payload).encode("utf-8"))
            vault_data = _normalize_vault_data(json.loads(raw.decode("utf-8")))
        except InvalidToken as exc:
            raise VaultLockedError("Chave do cofre inválida. Desbloqueie novamente.") from exc
    else:
        salt_b64 = str(pf_row.vault_salt or "")
        stored_payload = str(pf_row.encrypted_payload)
        salt = base64.b64decode(salt_b64) if salt_b64 else b""
        if stored_payload.startswith("v2:"):
            key = _derive_server_user_key_v2(root_dir, user_id, salt, purpose="vault")
            token = stored_payload[3:].encode("utf-8")
        else:
            key = _derive_server_user_key_v1(root_dir, user_id, salt, purpose="vault")
            token = stored_payload.encode("utf-8")
        try:
            raw = Fernet(key).decrypt(token)
            vault_data = _normalize_vault_data(json.loads(raw.decode("utf-8")))
        except InvalidToken as exc:
            raise VaultDecryptionError(
                "Não foi possível descriptografar sua carteira na nuvem. Verifique a configuração de segurança (APP_SECRET_KEY)."
            ) from exc

    saved_projections: dict[str, Any] = {}
    if st_row is not None:
        try:
            parsed_state = json.loads(st_row.state_json)
            if isinstance(parsed_state, dict) and isinstance(parsed_state.get("projections"), dict):
                saved_projections = parsed_state["projections"]
        except Exception:
            pass

    return vault_data, vault_status, saved_projections


# ===== Per-User State (favorites, projections, presets) =====
def read_user_state(root_dir: str | Path, user_id: str) -> dict[str, Any]:
    with get_session(root_dir) as session:
        row = session.get(UserState, user_id)
        if row is None:
            return _empty_user_state()
        try:
            parsed = json.loads(row.state_json)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return _empty_user_state()


def write_user_state(root_dir: str | Path, user_id: str, state_data: dict[str, Any]) -> None:
    raw = json.dumps(state_data, ensure_ascii=False)
    with get_session(root_dir) as session:
        row = session.get(UserState, user_id)
        if row is None:
            session.add(UserState(user_id=user_id, state_json=raw, updated_at=_utcnow()))
        else:
            row.state_json = raw
            row.updated_at = _utcnow()
        session.commit()


# ===== Per-User Config (AI provider, encrypted API key, quota limits) =====
_INTERNAL_CONFIG_KEYS = ("apiKey", "apiKeyEnc", "apiKeySalt", "apiKeyEncVer")


def _prepare_config_for_storage(root_dir: str | Path, user_id: str, cfg: dict[str, Any]) -> dict[str, Any]:
    cleaned = {k: v for k, v in cfg.items() if k not in _INTERNAL_CONFIG_KEYS}
    api_key = str(cfg.get("apiKey") or "").strip()
    if api_key:
        salt = os.urandom(16)
        ckey = _derive_server_user_key_v2(root_dir, user_id, salt, purpose="apikey")
        cleaned["apiKeyEnc"] = Fernet(ckey).encrypt(api_key.encode("utf-8")).decode("utf-8")
        cleaned["apiKeySalt"] = base64.b64encode(salt).decode("ascii")
        cleaned["apiKeyEncVer"] = 2
    else:
        cleaned["apiKeyEnc"] = ""
        cleaned["apiKeySalt"] = ""
        cleaned["apiKeyEncVer"] = 2
    return cleaned


def read_user_config(root_dir: str | Path, user_id: str) -> dict[str, Any]:
    defaults = get_default_config()
    with get_session(root_dir) as session:
        row = session.get(UserConfig, user_id)
        if row is None:
            return defaults
        try:
            saved = json.loads(row.config_json)
        except Exception:
            return defaults

    if not isinstance(saved, dict):
        return defaults
    merged = {**defaults}
    for k, v in saved.items():
        if k not in _INTERNAL_CONFIG_KEYS and v is not None:
            merged[k] = v

    enc_key = str(saved.get("apiKeyEnc") or "").strip()
    if enc_key:
        try:
            enc_ver = saved.get("apiKeyEncVer")
            salt_b64 = str(saved.get("apiKeySalt") or "").strip()
            if enc_ver == 2 and salt_b64:
                salt = base64.b64decode(salt_b64)
                ckey = _derive_server_user_key_v2(root_dir, user_id, salt, purpose="apikey")
            else:
                ckey = _derive_server_user_key_v1(root_dir, user_id, b"apikey", purpose="config")
            merged["apiKey"] = Fernet(ckey).decrypt(enc_key.encode("utf-8")).decode("utf-8")
        except Exception:
            merged["apiKey"] = ""
    else:
        merged["apiKey"] = ""
    return merged


def write_user_config(root_dir: str | Path, user_id: str, cfg: dict[str, Any]) -> None:
    to_store = _prepare_config_for_storage(root_dir, user_id, cfg)
    raw = json.dumps(to_store, ensure_ascii=False)
    with get_session(root_dir) as session:
        row = session.get(UserConfig, user_id)
        if row is None:
            session.add(UserConfig(user_id=user_id, config_json=raw, updated_at=_utcnow()))
        else:
            row.config_json = raw
            row.updated_at = _utcnow()
        session.commit()


def user_quota_root(root_dir: str | Path, user_id: str) -> Path:
    return Path(root_dir) / "data" / "users" / str(user_id)
