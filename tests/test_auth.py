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
    monkeypatch.setenv("APP_SECRET_KEY", "test-vercel-rewrite-secret-12345")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("VERCEL", "1")

    import api.index as vercel_entry

    client = TestClient(vercel_entry.app)

    h = client.get("/api/index.py?__vpath=health")
    assert h.status_code == 200
    assert h.json()["ok"] is True

    me = client.get("/api/index.py?__vpath=auth/me")
    assert me.status_code == 200
    assert me.json()["authenticated"] is False

    reg = client.post(
        "/api/index.py?__vpath=auth/register",
        json={"name": "Vercel User", "email": "vercel@exemplo.com", "password": "Password123"},
    )
    assert reg.status_code == 200
    assert reg.cookies.get(SESSION_COOKIE_NAME) or client.cookies.get(SESSION_COOKIE_NAME)

    login = client.post(
        "/api/index.py?__vpath=auth/login",
        json={"email": "vercel@exemplo.com", "password": "Password123"},
    )
    assert login.status_code == 200

    add = client.post(
        "/api/index.py?__vpath=portfolio/transactions",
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
        json={"quantity": 12, "unitPrice": 41.0},
    )
    assert upd.status_code == 200
    assert upd.json()["transaction"]["quantity"] == 12

    tks = client.get("/api/index.py?__vpath=portfolio/tickers&extra=1")
    assert tks.status_code == 200
    assert tks.json()["stockTickers"] == ["PETR4"]

    rem = client.delete(f"/api/index.py?__vpath=portfolio/transactions/{tx_id}")
    assert rem.status_code == 200

    # Also test fallback header restoration when __vpath is absent
    h_hdr = client.get("/api/index.py", headers={"x-vercel-original-path": "/api/health"})
    assert h_hdr.status_code == 200
    assert h_hdr.json()["ok"] is True

    dispose_all_engines()
