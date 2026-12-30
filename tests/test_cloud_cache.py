from __future__ import annotations

import asyncio
import io
import json
import shutil
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from backend import ai_engine, database, portfolio_engine, public_intel
from backend.database import (
    MarketCache,
    delete_expired_db_caches,
    dispose_all_engines,
    get_session,
    load_tiered_dict_cache,
    read_db_market_cache,
    read_tiered_cache,
    write_db_market_cache,
    write_tiered_cache,
)


@pytest.fixture()
def cloud_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "cloud_test.db"
    dispose_all_engines()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.resolve().as_posix()}")
    yield tmp_path
    dispose_all_engines()


def test_tiered_cache_hydrates_tmp_and_avoids_repeat_db_reads(
    cloud_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_path = cloud_db / "data" / "sample_cache.json"
    payload = {"stocks": [{"ticker": "PETR4", "price": 40.5}], "updatedAt": "2026-12-30"}

    write_tiered_cache(cloud_db, cache_path, "sample_cache", payload)
    assert cache_path.exists()
    assert read_db_market_cache(cloud_db, "sample_cache", expected_type=dict) == payload

    # Simulate cold start: delete local /tmp file
    cache_path.unlink()
    assert not cache_path.exists()

    hit = read_tiered_cache(cloud_db, cache_path, "sample_cache", max_age_hours=12.0, expected_type=dict)
    assert hit == payload
    # Must re-hydrate local /tmp file immediately
    assert cache_path.exists()

    # Warm container: second read must hit /tmp without querying DB at all
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("DB should not be read when /tmp cache is warm")

    monkeypatch.setattr(database, "read_db_market_cache", _boom)
    warm_hit = read_tiered_cache(cloud_db, cache_path, "sample_cache", max_age_hours=12.0, expected_type=dict)
    assert warm_hit == payload


def test_load_tiered_dict_cache_hydrates_and_skips_db_when_warm(
    cloud_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_path = cloud_db / "data" / "inc_cache.json"
    payload = {"PETR4": {"fetchedAt": time.time(), "series": {"2026-12-29": 40.1}}}

    write_tiered_cache(cloud_db, cache_path, "inc_cache", payload)
    cache_path.unlink()

    loaded = load_tiered_dict_cache(cloud_db, cache_path, "inc_cache", max_age_hours=72.0)
    assert loaded == payload
    assert cache_path.exists()

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("DB should not be read when /tmp dict cache exists")

    monkeypatch.setattr(database, "read_db_market_cache", _boom)
    warm_loaded = load_tiered_dict_cache(cloud_db, cache_path, "inc_cache", max_age_hours=72.0)
    assert warm_loaded == payload


def test_portfolio_shared_caches_survive_tmp_wipe_without_network(
    cloud_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = time.time()

    # Seed stocks_cache in DB only
    stocks_payload = {"stocks": [{"ticker": "PETR4", "price": 41.0, "dy": 10.5}]}
    write_db_market_cache(cloud_db, "stocks_cache", stocks_payload)
    assert portfolio_engine._load_shared_stocks_cache(cloud_db) == stocks_payload
    assert (cloud_db / "data" / "stocks_cache.json").exists()

    # Seed fii_cache (>50 items), tesouro_history_cache, benchmarks_cache in DB only
    fii_payload = {
        f"MXRF{i:02d}": {"ticker": f"MXRF{i:02d}", "price": 10.0, "assetClass": "fii"}
        for i in range(60)
    }
    write_db_market_cache(cloud_db, "fii_cache", fii_payload)

    earliest = date.today() - timedelta(days=30)
    td_payload = {
        "TESOURO IPCA+ 2035": {
            "fetchedAt": now,
            "earliestDate": (earliest - timedelta(days=10)).strftime("%Y-%m-%d"),
            "series": {"2026-12-20": 2345.67},
        }
    }
    write_db_market_cache(cloud_db, "tesouro_history_cache", td_payload)

    bm_payload = {
        "fetchedAt": now,
        "startYm": "2020-01",
        "items": {
            m["key"]: {"source": m["source"], "monthlyReturns": {"2026-11": 0.9}}
            for m in portfolio_engine.BENCHMARK_META
        },
    }
    write_db_market_cache(cloud_db, "benchmarks_cache", bm_payload)

    def _no_network(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("External network client should not be called on DB cache hit")

    monkeypatch.setattr(portfolio_engine, "create_async_client", _no_network)

    fii_res = asyncio.run(portfolio_engine.get_fii_catalog(cloud_db))
    assert len(fii_res) == 60
    assert (cloud_db / "data" / "fii_cache.json").exists()

    td_res = asyncio.run(
        portfolio_engine.get_tesouro_direto_history(cloud_db, ["TESOURO IPCA+ 2035"], earliest_date=earliest)
    )
    assert td_res["TESOURO IPCA+ 2035"] == {"2026-12-20": 2345.67}
    assert (cloud_db / "data" / "tesouro_history_cache.json").exists()

    bm_res = asyncio.run(portfolio_engine.get_benchmarks_history(cloud_db, earliest_date=earliest))
    assert bm_res["cdi"]["monthlyReturns"] == {"2026-11": 0.9}
    assert (cloud_db / "data" / "benchmarks_cache.json").exists()


def test_ai_cache_and_quota_persist_per_user_across_tmp_wipe(cloud_db: Path) -> None:
    user_a_root = cloud_db / "data" / "users" / "uid-alpha"
    user_b_root = cloud_db / "data" / "users" / "uid-beta"

    cache_key = ai_engine.get_ai_cache_key("stock|PETR4|gemini-helium")
    ai_payload = {
        "mode": "stock",
        "ticker": "PETR4",
        "llmUsed": True,
        "provider": "gemini",
        "modelUsed": "gemini-helium",
        "markdown": "Análise em cache na nuvem.",
    }
    ai_engine.write_ai_cache(user_a_root, cache_key, ai_payload)
    ai_engine.record_ai_quota_usage(user_a_root, model="gemini-helium", input_tokens=500, total_tokens=900)
    ai_engine.record_ai_quota_usage(user_a_root, model="gemini-helium", input_tokens=600, total_tokens=1100)

    # Simulate cold start: wipe user local directories completely
    shutil.rmtree(cloud_db / "data" / "users", ignore_errors=True)
    assert not user_a_root.exists()

    # User A cache survives and hydrates /tmp
    hit_a = ai_engine.read_ai_cache(user_a_root, cache_key, ttl_minutes=360)
    assert hit_a == ai_payload
    assert (user_a_root / "data" / "ai_cache" / f"{cache_key}.json").exists()

    # User B does not see User A's cache or quota
    assert ai_engine.read_ai_cache(user_b_root, cache_key, ttl_minutes=360) is None
    st_a = ai_engine.get_ai_quota_status(root_dir=user_a_root, config={"rpdLimit": 20, "rpmLimit": 5})
    st_b = ai_engine.get_ai_quota_status(root_dir=user_b_root, config={"rpdLimit": 20, "rpmLimit": 5})
    assert st_a["rpdUsed"] == 2
    assert st_a["rpdRemaining"] == 18
    assert st_b["rpdUsed"] == 0

    # Reset User A quota clears DB + local
    ai_engine.reset_ai_quota(user_a_root)
    shutil.rmtree(user_a_root, ignore_errors=True)
    st_a_after = ai_engine.get_ai_quota_status(root_dir=user_a_root, config={"rpdLimit": 20, "rpmLimit": 5})
    assert st_a_after["rpdUsed"] == 0


def test_delete_expired_db_caches_only_prunes_stale_prefixed_rows(cloud_db: Path) -> None:
    write_db_market_cache(cloud_db, "stocks_cache", {"stocks": [{"ticker": "VALE3"}]})
    write_db_market_cache(cloud_db, "ai_cache:u1:fresh", {"ok": True})
    write_db_market_cache(cloud_db, "ai_cache:u1:stale", {"ok": False})

    stale_ts = datetime.now(timezone.utc) - timedelta(hours=30)
    with get_session(cloud_db) as session:
        stale_row = session.get(MarketCache, "ai_cache:u1:stale")
        assert stale_row is not None
        stale_row.updated_at = stale_ts
        stocks_row = session.get(MarketCache, "stocks_cache")
        assert stocks_row is not None
        stocks_row.updated_at = stale_ts
        session.commit()

    deleted = delete_expired_db_caches(cloud_db, "ai_cache:", max_age_hours=24.0)
    assert deleted == 1

    with get_session(cloud_db) as session:
        assert session.get(MarketCache, "ai_cache:u1:stale") is None
        assert session.get(MarketCache, "ai_cache:u1:fresh") is not None
        assert session.get(MarketCache, "stocks_cache") is not None


def _build_synthetic_cvm_zip() -> bytes:
    today = datetime.now()
    rows = [
        "CNPJ_Companhia;Nome_Companhia;Codigo_CVM;Data_Referencia;Categoria;Tipo;Especie;Assunto;Data_Entrega;Tipo_Apresentacao;Protocolo_Entrega;Versao;Link_Download"
    ]
    long_subject = "A" * 230
    # 12 recent filings + 1 duplicate + 3 old (>300d) filings
    for i in range(12):
        dt = (today - timedelta(days=i * 5)).strftime("%Y-%m-%d")
        subj = long_subject if i == 0 else f"Fato relevante numero {i}"
        typ = subj if i == 1 else "Comunicado"
        rows.append(
            f"00.000.000/0001-00;PETROLEO BRASILEIRO S.A. PETROBRAS;9512;{dt};Fato Relevante;{typ};;{subj};{dt};AP;123;1;https://cvm.example/{i}"
        )
        if i == 2:
            # Exact duplicate on same day
            rows.append(
                f"00.000.000/0001-00;PETROLEO BRASILEIRO S.A. PETROBRAS;9512;{dt};Fato Relevante;{typ};;{subj};{dt};AP;124;2;https://cvm.example/{i}_dup"
            )
    for i in range(3):
        dt = (today - timedelta(days=310 + i * 10)).strftime("%Y-%m-%d")
        rows.append(
            f"00.000.000/0001-00;PETROLEO BRASILEIRO S.A. PETROBRAS;9512;{dt};Fato Relevante;Old;;Antigo {i};{dt};AP;99{i};1;https://cvm.example/old_{i}"
        )

    # Infrequent issuer: only old filings (>300d) -> keeps latest 2
    for i in range(4):
        dt = (today - timedelta(days=320 + i * 20)).strftime("%Y-%m-%d")
        rows.append(
            f"11.111.111/0001-11;EMPRESA RARA S.A.;1111;{dt};Comunicado ao Mercado;Com;;Aviso antigo {i};{dt};AP;88{i};1;https://cvm.example/rara_{i}"
        )

    csv_bytes = "\n".join(rows).encode("latin-1")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ipe_cia_aberta_2026.csv", csv_bytes)
    return buf.getvalue()


def test_cvm_compaction_and_db_hydration(
    cloud_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zip_bytes = _build_synthetic_cvm_zip()
    parsed = public_intel._parse_cvm_zip_bytes(zip_bytes)
    by_name = {c["raw"]: c for c in parsed}

    petr = by_name["PETROLEO BRASILEIRO S.A. PETROBRAS"]
    assert len(petr["filings"]) == 8
    assert len(petr["filings"][0]["subject"]) == 180
    assert petr["filings"][1]["type"] == ""  # omitted when identical to subject
    # Required keys preserved
    for f in petr["filings"]:
        assert {"isoDate", "date", "category", "type", "subject", "url"}.issubset(f.keys())
    # Duplicate dropped
    assert len({(f["isoDate"], f["category"], f["subject"]) for f in petr["filings"]}) == 8

    rara = by_name["EMPRESA RARA S.A."]
    assert len(rara["filings"]) == 2

    # Persist to DB and test Layer 2 hydration with zero network
    yr = datetime.now().year
    cache_key = f"cvm_ipe_{yr}"
    write_db_market_cache(cloud_db, cache_key, parsed)
    public_intel._CVM_INDEX_MEM = None
    public_intel._CVM_INDEX_MEM_AT = 0.0

    def _no_network(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("CVM ZIP should not be downloaded on DB cache hit")

    monkeypatch.setattr(public_intel, "create_async_client", _no_network)
    loaded = asyncio.run(public_intel.get_cvm_recent_filings_index(cloud_db))
    assert len(loaded) == 2
    assert (cloud_db / "data" / f"cvm_ipe_{yr}.json").exists()

    # Reset memory cache for clean state
    public_intel._CVM_INDEX_MEM = None
    public_intel._CVM_INDEX_MEM_AT = 0.0


def test_one_hour_ttl_expiration_and_stale_fallback(cloud_db: Path) -> None:
    stocks_payload = {"stocks": [{"ticker": "ITUB4", "price": 34.5}]}
    fii_payload = {
        f"HGLG{i:02d}": {"ticker": f"HGLG{i:02d}", "price": 160.0, "assetClass": "fii"}
        for i in range(60)
    }
    write_db_market_cache(cloud_db, "stocks_cache", stocks_payload)
    write_db_market_cache(cloud_db, "fii_cache", fii_payload)

    # 30 minutes old: still fresh for 1h TTL
    ts_30m = datetime.now(timezone.utc) - timedelta(minutes=30)
    with get_session(cloud_db) as session:
        for key in ("stocks_cache", "fii_cache"):
            row = session.get(MarketCache, key)
            assert row is not None
            row.updated_at = ts_30m
        session.commit()

    assert read_tiered_cache(cloud_db, None, "fii_cache", max_age_hours=1.0, expected_type=dict) == fii_payload
    assert portfolio_engine._load_shared_stocks_cache(cloud_db, max_age_hours=1.0, allow_stale_fallback=False) == stocks_payload

    # Delete local hydrated file and backdate DB rows to 2 hours old: expired for 1h TTL
    local_stocks = cloud_db / "data" / "stocks_cache.json"
    if local_stocks.exists():
        local_stocks.unlink()

    ts_2h = datetime.now(timezone.utc) - timedelta(hours=2)
    with get_session(cloud_db) as session:
        for key in ("stocks_cache", "fii_cache"):
            row = session.get(MarketCache, key)
            assert row is not None
            row.updated_at = ts_2h
        session.commit()

    assert read_tiered_cache(cloud_db, None, "fii_cache", max_age_hours=1.0, expected_type=dict) is None
    assert portfolio_engine._load_shared_stocks_cache(cloud_db, max_age_hours=1.0, allow_stale_fallback=False) == {}
    # Stale fallback preserves fundamentals/search while refresh happens
    assert portfolio_engine._load_shared_stocks_cache(cloud_db, max_age_hours=1.0, allow_stale_fallback=True) == stocks_payload


def test_manual_sync_cooldown_enforced_across_tmp_and_db(
    cloud_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient
    from backend import app as app_mod

    monkeypatch.setattr(app_mod, "_runtime_root", lambda: cloud_db)
    app_mod._MANUAL_SYNC_LAST_TS.clear()

    calls = 0

    async def _fake_sync() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        return {
            "stocks": [{"ticker": "PETR4", "price": 41.2}],
            "count": 1,
            "selic": 13.75,
            "updatedAt": datetime.now(timezone.utc).isoformat(),
        }

    monkeypatch.setattr(app_mod, "_sync_and_store_stocks_cache", _fake_sync)

    client = TestClient(app_mod.app)

    # Anonymous manual sync is blocked
    assert client.post("/api/sync").status_code == 401

    # Authenticate user for manual sync cooldown tests
    monkeypatch.setenv("APP_SECRET_KEY", "test-cloud-cache-secret-key-12345678")
    r_reg = client.post(
        "/api/auth/register",
        json={"name": "Sync Tester", "email": "sync@exemplo.com", "password": "StrongPassword123"},
    )
    assert r_reg.status_code == 200

    # First manual sync succeeds
    r1 = client.post("/api/sync")
    assert r1.status_code == 200
    assert r1.json()["cooldownSeconds"] == 120
    assert calls == 1

    # Immediate repeat is rejected with HTTP 429 and does not invoke sync
    r2 = client.post("/api/sync")
    assert r2.status_code == 429
    assert int(r2.headers["Retry-After"]) > 0
    assert r2.json()["retryAfterSeconds"] > 0
    assert "Aguarde" in r2.json()["error"]
    assert calls == 1

    # Simulate cold container: clear in-memory dict + delete local /tmp meta file
    app_mod._MANUAL_SYNC_LAST_TS.clear()
    meta_file = cloud_db / "data" / "manual_sync_meta.json"
    if meta_file.exists():
        meta_file.unlink()
    r3 = client.post("/api/sync")
    assert r3.status_code == 429
    assert calls == 1

    # Backdate last sync beyond cooldown window (130s ago) -> allowed again
    old_ts = time.time() - 130.0
    app_mod._MANUAL_SYNC_LAST_TS.clear()
    write_db_market_cache(cloud_db, "manual_sync_meta", {"lastSyncTs": old_ts})
    r4 = client.post("/api/sync")
    assert r4.status_code == 200
    assert calls == 2

    app_mod._MANUAL_SYNC_LAST_TS.clear()


