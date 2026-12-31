from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, create_engine, delete, event, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

from backend.storage import ensure_directory, read_json_file, resolve_runtime_root, write_json_file
from backend.time_utils import now_utc

logger = logging.getLogger("b3.database")
_utcnow = now_utc


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    google_sub: Mapped[str | None] = mapped_column(String(128), unique=True, index=True, nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    auth_provider: Mapped[str] = mapped_column(String(20), nullable=False, default="local")
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class UserPortfolio(Base):
    __tablename__ = "user_portfolios"

    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    vault_mode: Mapped[str] = mapped_column(String(20), nullable=False, default="server")
    vault_salt: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    encrypted_payload: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class UserState(Base):
    __tablename__ = "user_states"

    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    state_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class UserConfig(Base):
    __tablename__ = "user_configs"

    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    config_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class MarketCache(Base):
    __tablename__ = "market_caches"

    cache_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class RateLimitBucket(Base):
    __tablename__ = "rate_limits"

    bucket_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


_ENGINES_LOCK = threading.Lock()
_ENGINES: dict[str, Engine] = {}
_SESSIONMAKERS: dict[str, sessionmaker[Session]] = {}
_RAM_CACHE_LOCK = threading.Lock()
_FILE_RAM_CACHE: dict[str, tuple[int, int, Any]] = {}
_MAX_RAM_CACHE_ENTRIES = 32


def _read_json_cached(cache_path: Path) -> Any | None:
    try:
        st = cache_path.stat()
    except OSError:
        return None
    key = str(cache_path)
    with _RAM_CACHE_LOCK:
        ent = _FILE_RAM_CACHE.get(key)
        if ent is not None and ent[0] == st.st_mtime_ns and ent[1] == st.st_size:
            return ent[2]
    data = read_json_file(cache_path)
    if data is not None:
        with _RAM_CACHE_LOCK:
            if len(_FILE_RAM_CACHE) >= _MAX_RAM_CACHE_ENTRIES:
                _FILE_RAM_CACHE.pop(next(iter(_FILE_RAM_CACHE)), None)
            _FILE_RAM_CACHE[key] = (st.st_mtime_ns, st.st_size, data)
    return data


def _invalidate_ram_cache(cache_path: Path | None) -> None:
    if cache_path is None:
        return
    with _RAM_CACHE_LOCK:
        _FILE_RAM_CACHE.pop(str(cache_path), None)


def normalize_database_url(url: str) -> str:
    raw = str(url or "").strip()
    if raw.startswith("postgres://"):
        return "postgresql+psycopg://" + raw[len("postgres://") :]
    if raw.startswith("postgresql://"):
        return "postgresql+psycopg://" + raw[len("postgresql://") :]
    return raw


def is_postgres_url(url: str) -> bool:
    return normalize_database_url(url).startswith("postgresql")


def get_database_url(root_dir: str | Path) -> str:
    env_url = os.getenv("DATABASE_URL", "").strip()
    if env_url:
        return normalize_database_url(env_url)
    rt_root = resolve_runtime_root(root_dir)
    db_path = ensure_directory(rt_root / "data") / "b3_valuation.db"
    return f"sqlite:///{db_path.resolve().as_posix()}"


def get_storage_backend_label(root_dir: str | Path) -> str:
    url = get_database_url(root_dir)
    return "PostgreSQL (Nuvem)" if is_postgres_url(url) else "SQLite Local"


def _ensure_user_oauth_columns(engine: Engine) -> None:
    """Idempotently add Google OAuth columns to existing users tables (SQLite and Postgres)."""
    insp = inspect(engine)
    if "users" not in insp.get_table_names():
        return
    existing = {c["name"] for c in insp.get_columns("users")}
    is_pg = engine.dialect.name == "postgresql"
    add_prefix = "ALTER TABLE users ADD COLUMN IF NOT EXISTS" if is_pg else "ALTER TABLE users ADD COLUMN"
    stmts: list[str] = []
    if "google_sub" not in existing:
        stmts.append(f"{add_prefix} google_sub VARCHAR(128)")
    if "avatar_url" not in existing:
        stmts.append(f"{add_prefix} avatar_url VARCHAR(512)")
    if "auth_provider" not in existing:
        stmts.append(f"{add_prefix} auth_provider VARCHAR(20) NOT NULL DEFAULT 'local'")
    if not stmts:
        return
    with engine.begin() as conn:
        for sql in stmts:
            conn.execute(text(sql))
        if "google_sub" not in existing:
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_google_sub ON users (google_sub)"))


def get_engine(root_dir: str | Path) -> Engine:
    db_url = get_database_url(root_dir)
    with _ENGINES_LOCK:
        existing = _ENGINES.get(db_url)
        if existing is not None:
            return existing

        if db_url.startswith("sqlite"):
            engine = create_engine(
                db_url,
                connect_args={"check_same_thread": False},
                future=True,
            )

            @event.listens_for(engine, "connect")
            def _set_sqlite_pragma(dbapi_connection, _connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.close()
        else:
            kwargs: dict[str, Any] = {"future": True}
            if os.getenv("DB_NULL_POOL") == "1":
                kwargs["poolclass"] = NullPool
            else:
                kwargs["pool_size"] = 2
                kwargs["max_overflow"] = 3
                kwargs["pool_pre_ping"] = True
                kwargs["pool_recycle"] = 60
            engine = create_engine(db_url, **kwargs)

        Base.metadata.create_all(engine)
        _ensure_user_oauth_columns(engine)
        _ENGINES[db_url] = engine
        _SESSIONMAKERS[db_url] = sessionmaker(bind=engine, expire_on_commit=False, future=True)
        return engine


def get_session(root_dir: str | Path) -> Session:
    db_url = get_database_url(root_dir)
    with _ENGINES_LOCK:
        maker = _SESSIONMAKERS.get(db_url)
    if maker is None:
        get_engine(root_dir)
        with _ENGINES_LOCK:
            maker = _SESSIONMAKERS[db_url]
    return maker()


def dispose_all_engines() -> None:
    with _ENGINES_LOCK:
        for eng in _ENGINES.values():
            try:
                eng.dispose()
            except Exception:
                pass
        _ENGINES.clear()
        _SESSIONMAKERS.clear()
    with _RAM_CACHE_LOCK:
        _FILE_RAM_CACHE.clear()


def is_db_cache_enabled() -> bool:
    return bool(os.getenv("DATABASE_URL", "").strip())


def _read_db_market_cache_entry(
    root_dir: str | Path,
    cache_key: str,
    max_age_hours: float = 24.0,
    expected_type: type | tuple[type, ...] = (dict, list),
) -> tuple[Any, float] | None:
    try:
        with get_session(root_dir) as session:
            row = session.get(MarketCache, cache_key)
            if row is None:
                return None
            updated = row.updated_at
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            if (_utcnow() - updated) > timedelta(hours=max_age_hours):
                return None
            data = json.loads(row.payload_json)
            if not isinstance(data, expected_type):
                return None
            return data, updated.timestamp()
    except Exception as exc:
        logger.warning("read_db_market_cache(%s) failed: %s", cache_key, exc)
        return None


def read_db_market_cache(
    root_dir: str | Path,
    cache_key: str,
    max_age_hours: float = 24.0,
    expected_type: type | tuple[type, ...] = (dict, list),
) -> Any | None:
    entry = _read_db_market_cache_entry(
        root_dir,
        cache_key,
        max_age_hours=max_age_hours,
        expected_type=expected_type,
    )
    return entry[0] if entry is not None else None


def write_db_market_cache(root_dir: str | Path, cache_key: str, payload: dict[str, Any] | list[Any]) -> None:
    try:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        now = _utcnow()
        for attempt in range(2):
            try:
                with get_session(root_dir) as session:
                    session.merge(MarketCache(cache_key=cache_key, payload_json=raw, updated_at=now))
                    session.commit()
                return
            except IntegrityError:
                if attempt == 1:
                    raise
    except Exception as exc:
        logger.warning("write_db_market_cache(%s) failed: %s", cache_key, exc)


def delete_expired_db_caches(root_dir: str | Path, key_prefix: str, max_age_hours: float = 24.0) -> int:
    try:
        cutoff = _utcnow() - timedelta(hours=max_age_hours)
        with get_session(root_dir) as session:
            res = session.execute(
                delete(MarketCache).where(
                    MarketCache.cache_key.startswith(key_prefix, autoescape=True),
                    MarketCache.updated_at < cutoff,
                )
            )
            session.commit()
            return int(res.rowcount or 0)
    except Exception as exc:
        logger.warning("delete_expired_db_caches(%s) failed: %s", key_prefix, exc)
        return 0


def _make_rate_limit_key(namespace: str, identifier: str) -> str:
    ns = str(namespace or "default").strip().lower()[:32]
    digest = hashlib.sha256(f"{ns}:{str(identifier or '').strip().lower()}".encode("utf-8")).hexdigest()
    return f"{ns}:{digest[:64]}"


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def check_rate_limit(
    root_dir: str | Path,
    namespace: str,
    identifier: str,
    limit: int,
    window_seconds: int,
) -> tuple[bool, int]:
    """Read-only check whether the identifier is within the rate limit window."""
    key = _make_rate_limit_key(namespace, identifier)
    now = _utcnow()
    window = max(1, int(window_seconds))
    max_hits = max(1, int(limit))
    try:
        with get_session(root_dir) as session:
            row = session.get(RateLimitBucket, key)
            if row is None:
                return True, 0
            elapsed = (now - _ensure_utc(row.window_start)).total_seconds()
            if elapsed >= window:
                return True, 0
            if int(row.count or 0) >= max_hits:
                retry_after = max(1, int(math.ceil(window - elapsed)))
                return False, retry_after
            return True, 0
    except Exception as exc:
        logger.warning("check_rate_limit(%s) failed: %s", namespace, exc)
        return True, 0


def record_rate_limit_hit(
    root_dir: str | Path,
    namespace: str,
    identifier: str,
    window_seconds: int,
) -> int:
    """Increment the rate-limit bucket (starting a new window if expired)."""
    key = _make_rate_limit_key(namespace, identifier)
    now = _utcnow()
    window = max(1, int(window_seconds))
    for attempt in range(2):
        try:
            with get_session(root_dir) as session:
                row = session.get(RateLimitBucket, key)
                if row is None:
                    session.add(RateLimitBucket(bucket_key=key, count=1, window_start=now, updated_at=now))
                    session.commit()
                    return 1
                elapsed = (now - _ensure_utc(row.window_start)).total_seconds()
                if elapsed >= window:
                    row.count = 1
                    row.window_start = now
                else:
                    row.count = int(row.count or 0) + 1
                row.updated_at = now
                session.commit()
                return int(row.count)
        except IntegrityError:
            if attempt == 1:
                logger.warning("record_rate_limit_hit(%s) integrity conflict", namespace)
        except Exception as exc:
            logger.warning("record_rate_limit_hit(%s) failed: %s", namespace, exc)
            break
    return 0


def reset_rate_limit(root_dir: str | Path, namespace: str, identifier: str) -> None:
    key = _make_rate_limit_key(namespace, identifier)
    try:
        with get_session(root_dir) as session:
            row = session.get(RateLimitBucket, key)
            if row is not None:
                session.delete(row)
                session.commit()
    except Exception as exc:
        logger.warning("reset_rate_limit(%s) failed: %s", namespace, exc)


def consume_rate_limit(
    root_dir: str | Path,
    namespace: str,
    identifier: str,
    limit: int,
    window_seconds: int,
) -> tuple[bool, int]:
    """Check and increment atomically in one transaction (for register/unknown lookups)."""
    key = _make_rate_limit_key(namespace, identifier)
    now = _utcnow()
    window = max(1, int(window_seconds))
    max_hits = max(1, int(limit))
    for attempt in range(2):
        try:
            with get_session(root_dir) as session:
                row = session.get(RateLimitBucket, key)
                if row is None:
                    session.add(RateLimitBucket(bucket_key=key, count=1, window_start=now, updated_at=now))
                    session.commit()
                    return True, 0
                elapsed = (now - _ensure_utc(row.window_start)).total_seconds()
                if elapsed >= window:
                    row.count = 1
                    row.window_start = now
                    row.updated_at = now
                    session.commit()
                    return True, 0
                if int(row.count or 0) >= max_hits:
                    retry_after = max(1, int(math.ceil(window - elapsed)))
                    return False, retry_after
                row.count = int(row.count or 0) + 1
                row.updated_at = now
                session.commit()
                return True, 0
        except IntegrityError:
            if attempt == 1:
                logger.warning("consume_rate_limit(%s) integrity conflict", namespace)
        except Exception as exc:
            logger.warning("consume_rate_limit(%s) failed: %s", namespace, exc)
            break
    return True, 0


def _hydrate_local_cache(cache_path: Path, data: Any, updated_ts: float | None = None) -> None:
    try:
        write_json_file(cache_path, data)
        if updated_ts is not None and updated_ts > 0:
            os.utime(cache_path, (updated_ts, updated_ts))
        _invalidate_ram_cache(cache_path)
    except Exception as exc:
        logger.warning("hydrate_local_cache(%s) failed: %s", cache_path.name, exc)


def warm_tiered_caches_batch(
    root_dir: str | Path,
    specs: list[tuple[Path, str, float]],
) -> int:
    """Hydrate multiple missing/stale /tmp caches from DB in ONE SQL query."""
    if not is_db_cache_enabled() or not specs:
        return 0
    now_ts = time.time()
    needed: dict[str, tuple[Path, float]] = {}
    for cache_path, cache_key, max_age_hours in specs:
        try:
            if cache_path.exists():
                age_hours = (now_ts - cache_path.stat().st_mtime) / 3600.0
                if age_hours < max_age_hours:
                    continue
        except OSError:
            pass
        needed[cache_key] = (cache_path, max_age_hours)
    if not needed:
        return 0

    hydrated = 0
    try:
        with get_session(root_dir) as session:
            rows = session.scalars(
                select(MarketCache).where(MarketCache.cache_key.in_(list(needed.keys())))
            ).all()
        now_dt = _utcnow()
        for row in rows:
            spec = needed.get(row.cache_key)
            if spec is None:
                continue
            c_path, max_age_h = spec
            updated = row.updated_at
            if updated.tzinfo is None:
                updated = updated.replace(tzinfo=timezone.utc)
            if (now_dt - updated) > timedelta(hours=max_age_h):
                continue
            try:
                data = json.loads(row.payload_json)
            except Exception:
                continue
            if data:
                _hydrate_local_cache(c_path, data, updated_ts=updated.timestamp())
                hydrated += 1
    except Exception as exc:
        logger.warning("warm_tiered_caches_batch failed: %s", exc)
    return hydrated


def read_tiered_cache(
    root_dir: str | Path,
    cache_path: Path | None,
    cache_key: str,
    max_age_hours: float = 12.0,
    expected_type: type | tuple[type, ...] = dict,
) -> Any | None:
    if cache_path is not None and cache_path.exists():
        try:
            age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
            if age_hours < max_age_hours:
                cached = _read_json_cached(cache_path)
                if isinstance(cached, expected_type) and bool(cached):
                    return cached
        except Exception:
            pass
    if is_db_cache_enabled():
        db_entry = _read_db_market_cache_entry(
            root_dir,
            cache_key,
            max_age_hours=max_age_hours,
            expected_type=expected_type,
        )
        if db_entry is not None:
            db_cached, db_ts = db_entry
            if bool(db_cached):
                if cache_path is not None:
                    _hydrate_local_cache(cache_path, db_cached, updated_ts=db_ts)
                return db_cached
    return None


def load_tiered_dict_cache(
    root_dir: str | Path,
    cache_path: Path,
    cache_key: str,
    max_age_hours: float = 72.0,
) -> dict[str, Any]:
    if cache_path.exists():
        try:
            age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
            if age_hours < max_age_hours:
                cached = _read_json_cached(cache_path)
                if isinstance(cached, dict) and bool(cached):
                    return dict(cached)
        except Exception:
            pass
    if is_db_cache_enabled():
        db_entry = _read_db_market_cache_entry(
            root_dir,
            cache_key,
            max_age_hours=max_age_hours,
            expected_type=dict,
        )
        if db_entry is not None:
            db_cached, db_ts = db_entry
            if isinstance(db_cached, dict) and bool(db_cached):
                _hydrate_local_cache(cache_path, db_cached, updated_ts=db_ts)
                return dict(db_cached)
    return {}


def write_tiered_cache(
    root_dir: str | Path,
    cache_path: Path | None,
    cache_key: str,
    payload: dict[str, Any] | list[Any],
) -> None:
    if cache_path is not None:
        try:
            write_json_file(cache_path, payload)
            _invalidate_ram_cache(cache_path)
        except Exception:
            pass
    if is_db_cache_enabled():
        write_db_market_cache(root_dir, cache_key, payload)
