from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend import app as app_mod
from backend.auth import (
    SESSION_COOKIE_NAME,
    create_session_token,
    hash_password,
    verify_password,
    verify_session_token,
)
from backend.database import dispose_all_engines, normalize_database_url
from backend.storage import resolve_runtime_root
from backend.vault import default_vault_data, read_vault, write_vault


def test_password_hashing_and_session_tokens(tmp_path: Path) -> None:
    h = hash_password("SenhaForte123")
    assert h.startswith("pbkdf2_sha256$")
    assert verify_password("SenhaForte123", h) is True
    assert verify_password("SenhaErrada", h) is False
    assert verify_password("x", "formato_invalido") is False

    tok = create_session_token(tmp_path, "user-abc", token_version=2, ttl_seconds=60)
    payload = verify_session_token(tmp_path, tok)
    assert payload is not None
    assert payload["uid"] == "user-abc"
    assert payload["tv"] == 2

    # Tampered signature fails
    tampered = tok[:-2] + ("AA" if tok[-2:] != "AA" else "BB")
    assert verify_session_token(tmp_path, tampered) is None

    # Expired token fails
    expired = create_session_token(tmp_path, "user-abc", token_version=2, ttl_seconds=-10)
    assert verify_session_token(tmp_path, expired) is None


def test_database_url_normalization_and_vercel_runtime_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert normalize_database_url("postgres://u:p@host/db?sslmode=require") == "postgresql+psycopg://u:p@host/db?sslmode=require"
    assert normalize_database_url("postgresql://u:p@host/db") == "postgresql+psycopg://u:p@host/db"
    assert normalize_database_url("sqlite:///C:/tmp/a.db") == "sqlite:///C:/tmp/a.db"

    monkeypatch.delenv("B3_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("VERCEL", "1")
    rt = resolve_runtime_root(tmp_path)
    assert "b3_ai_valuation" in str(rt)
    assert rt != tmp_path

    custom_rt = tmp_path / "custom_rt"
    monkeypatch.setenv("B3_RUNTIME_DIR", str(custom_rt))
    assert resolve_runtime_root(tmp_path) == custom_rt.resolve()


def test_auth_lifecycle_and_strict_multi_user_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dispose_all_engines()
    monkeypatch.setenv("B3_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-for-auth-suite-12345")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)

    # Create a legacy local vault file to test safe read-only migration into the FIRST account only
    legacy_vault = default_vault_data()
    legacy_vault["transactions"].append(
        {
            "id": "leg-1",
            "date": "2026-01-10",
            "operation": "compra",
            "assetClass": "acao",
            "ticker": "BBSE3",
            "name": "BB Seguridade",
            "quantity": 10,
            "unitPrice": 35.0,
            "fees": 0.0,
            "source": "manual",
        }
    )
    write_vault(tmp_path, legacy_vault)
    legacy_vault_path = tmp_path / "data" / "portfolio_vault.enc"
    legacy_bytes_before = legacy_vault_path.read_bytes()

    client_a = TestClient(app_mod.app)
    client_b = TestClient(app_mod.app)

    # Anonymous state
    me_anon = client_a.get("/api/auth/me")
    assert me_anon.status_code == 200
    assert me_anon.json()["authenticated"] is False
    assert me_anon.json()["hasLegacyLocalVault"] is True
    assert client_a.get("/api/portfolio/dashboard").status_code == 401
    assert client_a.get("/api/portfolio/tickers").json() == {
        "authenticated": False,
        "locked": False,
        "tickers": [],
        "stockTickers": [],
    }

    # Register Account A importing legacy vault
    reg_a = client_a.post(
        "/api/auth/register",
        json={
            "name": "Ana Silva",
            "email": "ana@exemplo.com",
            "password": "AnaPassword1",
            "importLocalData": True,
        },
    )
    assert reg_a.status_code == 200
    assert reg_a.json()["ok"] is True
    assert reg_a.json()["legacyImported"] is True
    # Legacy vault file MUST remain completely untouched
    assert legacy_vault_path.read_bytes() == legacy_bytes_before
    assert read_vault(tmp_path)["transactions"][0]["ticker"] == "BBSE3"

    # Duplicate email returns 409
    dup = client_b.post(
        "/api/auth/register",
        json={"name": "Fake Ana", "email": "ANA@exemplo.com", "password": "Password123"},
    )
    assert dup.status_code == 409

    # Register Account B (legacy flag must NOT import Account A's or legacy vault)
    assert client_b.get("/api/auth/me").json()["hasLegacyLocalVault"] is False
    reg_b = client_b.post(
        "/api/auth/register",
        json={
            "name": "Bruno Costa",
            "email": "bruno@exemplo.com",
            "password": "BrunoPassword1",
            "importLocalData": True,
        },
    )
    assert reg_b.status_code == 200
    assert reg_b.json()["legacyImported"] is False

    # Account A adds PETR4, sets favorites & Gemini API key
    tx_a = client_a.post(
        "/api/portfolio/transactions",
        json={"assetClass": "acao", "operation": "compra", "ticker": "PETR4", "date": "2026-02-01", "quantity": 10, "unitPrice": 40.0},
    )
    assert tx_a.status_code == 200
    tx_a_id = tx_a.json()["transaction"]["id"]
    assert client_a.post("/api/user-state", json={"favorites": ["PETR4"], "portfolio": [], "projections": {}, "presets": {}}).status_code == 200
    assert client_a.post("/api/config", json={"aiProvider": "gemini", "apiKey": "AIzaSyTESTKEY_ANA_1234"}).status_code == 200

    # Account B adds ITUB4, must NOT see Ana's transactions, favorites, or API key
    assert client_b.get("/api/portfolio/tickers").json()["stockTickers"] == []
    assert client_b.get("/api/user-state").json()["favorites"] == []
    cfg_b = client_b.get("/api/config").json()
    assert cfg_b["hasApiKey"] is False
    assert "apiKey" not in cfg_b

    cfg_a = client_a.get("/api/config").json()
    assert cfg_a["hasApiKey"] is True
    assert cfg_a["maskedApiKey"] == "AIza...1234"
    assert "AIzaSyTESTKEY_ANA_1234" not in json.dumps(cfg_a)

    # Cross-account delete must fail with 404
    assert client_b.delete(f"/api/portfolio/transactions/{tx_a_id}").status_code == 404

    tx_b = client_b.post(
        "/api/portfolio/transactions",
        json={"assetClass": "acao", "operation": "compra", "ticker": "ITUB4", "date": "2026-02-02", "quantity": 5, "unitPrice": 35.0},
    )
    assert tx_b.status_code == 200
    assert sorted(client_a.get("/api/portfolio/tickers").json()["stockTickers"]) == ["BBSE3", "PETR4"]
    assert client_b.get("/api/portfolio/tickers").json()["stockTickers"] == ["ITUB4"]

    # Locking Account A's secondary vault does NOT lock Account B
    assert client_a.post("/api/portfolio/vault/password", json={"currentPassword": "", "newPassword": "CofreAna123"}).status_code == 200
    assert client_a.post("/api/portfolio/vault/lock").status_code == 200
    assert client_a.get("/api/portfolio/dashboard").status_code == 423
    assert client_b.get("/api/portfolio/vault-status").json()["locked"] is False

    # Unlock Account A again
    assert client_a.post("/api/portfolio/vault/unlock", json={"password": "CofreAna123"}).status_code == 200
    assert client_a.get("/api/portfolio/vault-status").json()["locked"] is False

    # Password change invalidates OLD session token (token_version increment)
    old_cookie_a = client_a.cookies.get(SESSION_COOKIE_NAME)
    assert old_cookie_a
    pw_res = client_a.post(
        "/api/auth/password",
        json={"currentPassword": "AnaPassword1", "newPassword": "NewAnaPassword2"},
    )
    assert pw_res.status_code == 200
    assert client_a.get("/api/auth/me").json()["authenticated"] is True

    stale_client = TestClient(app_mod.app)
    stale_client.cookies.set(SESSION_COOKIE_NAME, old_cookie_a)
    assert stale_client.get("/api/auth/me").json()["authenticated"] is False

    # Logout & Login checks
    assert client_a.post("/api/auth/logout").status_code == 200
    assert client_a.get("/api/auth/me").json()["authenticated"] is False
    assert client_a.post("/api/auth/login", json={"email": "ana@exemplo.com", "password": "AnaPassword1"}).status_code == 401
    login_ok = client_a.post("/api/auth/login", json={"email": "ana@exemplo.com", "password": "NewAnaPassword2"})
    assert login_ok.status_code == 200
    assert login_ok.json()["user"]["email"] == "ana@exemplo.com"
    dispose_all_engines()


def test_vercel_api_index_rewrite_middleware(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dispose_all_engines()
    monkeypatch.setenv("B3_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("APP_SECRET_KEY", "test-vercel-rewrite-secret-key-123456")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("VERCEL", "1")

    import api.index as vercel_entry

    client = TestClient(vercel_entry.app)
    hdrs = {"Origin": "http://testserver"}

    h = client.get("/api/index.py?__vpath=health")
    assert h.status_code == 200
    assert h.json()["ok"] is True

    me = client.get("/api/index.py?__vpath=auth/me")
    assert me.status_code == 200
    assert me.json()["authenticated"] is False

    reg = client.post(
        "/api/index.py?__vpath=auth/register",
        headers=hdrs,
        json={"name": "Vercel User", "email": "vercel@exemplo.com", "password": "Password123"},
    )
    assert reg.status_code == 200
    assert reg.cookies.get(SESSION_COOKIE_NAME) or client.cookies.get(SESSION_COOKIE_NAME)

    login = client.post(
        "/api/index.py?__vpath=auth/login",
        headers=hdrs,
        json={"email": "vercel@exemplo.com", "password": "Password123"},
    )
    assert login.status_code == 200

    add = client.post(
        "/api/index.py?__vpath=portfolio/transactions",
        headers=hdrs,
        json={
            "assetClass": "acao",
            "operation": "compra",
            "ticker": "PETR4",
            "date": "2026-03-01",
            "quantity": 10,
            "unitPrice": 40.0,
        },
    )
    assert add.status_code == 200
    tx_id = add.json()["transaction"]["id"]

    upd = client.put(
        f"/api/index.py?__vpath=portfolio/transactions/{tx_id}",
        headers=hdrs,
        json={"quantity": 12, "unitPrice": 41.0},
    )
    assert upd.status_code == 200
    assert upd.json()["transaction"]["quantity"] == 12

    tks = client.get("/api/index.py?__vpath=portfolio/tickers&extra=1")
    assert tks.status_code == 200
    assert tks.json()["stockTickers"] == ["PETR4"]

    rem = client.delete(f"/api/index.py?__vpath=portfolio/transactions/{tx_id}", headers=hdrs)
    assert rem.status_code == 200

    # Also test fallback header restoration when __vpath is absent
    h_hdr = client.get("/api/index.py", headers={"x-vercel-original-path": "/api/health"})
    assert h_hdr.status_code == 200
    assert h_hdr.json()["ok"] is True

    dispose_all_engines()


def test_legacy_sqlite_migration_adds_oauth_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3
    from sqlalchemy import inspect
    from backend.database import get_engine

    dispose_all_engines()
    db_dir = tmp_path / "data"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "b3_valuation.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE users (
            id VARCHAR(36) PRIMARY KEY,
            email VARCHAR(255) NOT NULL UNIQUE,
            name VARCHAR(120) NOT NULL,
            password_hash VARCHAR(255) NOT NULL,
            token_version INTEGER NOT NULL DEFAULT 1,
            created_at DATETIME NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO users (id, email, name, password_hash, token_version, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("u1", "old@exemplo.com", "Old User", "pbkdf2_sha256$1$aa$bb", 1, "2026-12-01T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("B3_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    eng = get_engine(tmp_path)
    cols = {c["name"] for c in inspect(eng).get_columns("users")}
    assert {"google_sub", "avatar_url", "auth_provider"}.issubset(cols)
    # Re-running migration must be idempotent
    from backend.database import _ensure_user_oauth_columns
    _ensure_user_oauth_columns(eng)
    dispose_all_engines()


def test_google_oauth_flow_account_linking_and_vercel_rewrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock
    from urllib.parse import parse_qs, urlparse
    from backend.auth import OAUTH_STATE_COOKIE_NAME

    dispose_all_engines()
    monkeypatch.setenv("B3_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("APP_SECRET_KEY", "test-google-oauth-secret-key-123456")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)

    client = TestClient(app_mod.app)
    assert client.get("/api/auth/me").json()["googleAuthEnabled"] is False
    r_disabled = client.get("/api/auth/google/start", follow_redirects=False)
    assert r_disabled.status_code == 302
    assert r_disabled.headers["location"] == "/?auth_error=google_not_configured"

    # Enable Google OAuth
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-client-id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-client-secret")
    assert client.get("/api/auth/me").json()["googleAuthEnabled"] is True

    # 1) Start flow and extract state token
    r_start = client.get("/api/auth/google/start", follow_redirects=False)
    assert r_start.status_code == 302
    auth_loc = r_start.headers["location"]
    assert auth_loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    parsed = parse_qs(urlparse(auth_loc).query)
    state_tok = parsed["state"][0]
    assert client.cookies.get(OAUTH_STATE_COOKIE_NAME) == state_tok

    # 2) CSRF mismatch rejected
    r_csrf = client.get("/api/auth/google/callback?code=abc&state=tampered", follow_redirects=False)
    assert r_csrf.status_code == 302
    assert r_csrf.headers["location"] == "/?auth_error=google_state"

    # 3) Cancelled by user
    r_cancel = client.get("/api/auth/google/callback?error=access_denied", follow_redirects=False)
    assert r_cancel.status_code == 302
    assert r_cancel.headers["location"] == "/?auth_error=google_cancelled"

    # 4) Successful Google signup via Vercel rewrite
    mock_google = AsyncMock(
        return_value={
            "sub": "google-sub-111",
            "email": "maria@gmail.com",
            "name": "Maria Google",
            "picture": "https://lh3.googleusercontent.com/avatar.png",
        }
    )
    monkeypatch.setattr(app_mod, "exchange_google_code_for_userinfo", mock_google)

    r_start2 = client.get("/api/index.py?__vpath=auth/google/start", follow_redirects=False)
    assert r_start2.status_code == 302
    state_tok2 = parse_qs(urlparse(r_start2.headers["location"]).query)["state"][0]

    r_cb = client.get(
        f"/api/index.py?__vpath=auth/google/callback&code=goodcode&state={state_tok2}",
        follow_redirects=False,
    )
    assert r_cb.status_code == 302
    assert r_cb.headers["location"] == "/?auth=google_ok"

    me = client.get("/api/auth/me").json()
    assert me["authenticated"] is True
    assert me["user"]["email"] == "maria@gmail.com"
    assert me["user"]["hasGoogle"] is True
    assert me["user"]["hasPassword"] is False
    assert me["user"]["avatarUrl"] == "https://lh3.googleusercontent.com/avatar.png"

    # Passwordless Google user cannot log in with empty password
    assert client.post("/api/auth/login", json={"email": "maria@gmail.com", "password": ""}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "maria@gmail.com", "password": "!oauth_only"}).status_code == 401

    # Passwordless Google user can set a local password without currentPassword
    r_setpw = client.post("/api/auth/password", json={"currentPassword": "", "newPassword": "NovaSenhaLocal1"})
    assert r_setpw.status_code == 200
    assert r_setpw.json()["user"]["hasPassword"] is True
    assert r_setpw.json()["user"]["authProvider"] == "both"

    # 5) Linking existing email+password account when logging in with Google
    client_local = TestClient(app_mod.app)
    r_loc = client_local.post(
        "/api/auth/register",
        json={"name": "Carlos Local", "email": "carlos@gmail.com", "password": "CarlosPassword1"},
    )
    assert r_loc.status_code == 200
    assert client_local.post(
        "/api/portfolio/transactions",
        json={"assetClass": "acao", "operation": "compra", "ticker": "VALE3", "date": "2026-03-01", "quantity": 7, "unitPrice": 60.0},
    ).status_code == 200
    client_local.post("/api/auth/logout")

    monkeypatch.setattr(
        app_mod,
        "exchange_google_code_for_userinfo",
        AsyncMock(
            return_value={
                "sub": "google-sub-222",
                "email": "carlos@gmail.com",
                "name": "Carlos Google",
                "picture": "https://lh3.googleusercontent.com/carlos.png",
            }
        ),
    )
    r_s3 = client_local.get("/api/auth/google/start", follow_redirects=False)
    st3 = parse_qs(urlparse(r_s3.headers["location"]).query)["state"][0]
    r_cb3 = client_local.get(f"/api/auth/google/callback?code=c3&state={st3}", follow_redirects=False)
    assert r_cb3.status_code == 302 and r_cb3.headers["location"] == "/?auth=google_ok"

    me_c = client_local.get("/api/auth/me").json()
    assert me_c["user"]["hasGoogle"] is True
    # Pre-ATO mitigation: unverified local password is invalidated upon Google OAuth auto-linking
    assert me_c["user"]["hasPassword"] is False
    assert me_c["user"]["authProvider"] == "google"
    assert client_local.get("/api/portfolio/tickers").json()["stockTickers"] == ["VALE3"]
    assert client_local.post("/api/auth/login", json={"email": "carlos@gmail.com", "password": "CarlosPassword1"}).status_code == 401

    dispose_all_engines()
