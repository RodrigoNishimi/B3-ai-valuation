from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, create_engine, delete, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

from backend.storage import ensure_directory, read_json_file, resolve_runtime_root, write_json_file


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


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


_ENGINES_LOCK = threading.Lock()
_ENGINES: dict[str, Engine] = {}
_SESSIONMAKERS: dict[str, sessionmaker[Session]] = {}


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
    stmts: list[str] = []
    if "google_sub" not in existing:
        stmts.append("ALTER TABLE users ADD COLUMN google_sub VARCHAR(128)")
    if "avatar_url" not in existing:
        stmts.append("ALTER TABLE users ADD COLUMN avatar_url VARCHAR(512)")
    if "auth_provider" not in existing:
        stmts.append("ALTER TABLE users ADD COLUMN auth_provider VARCHAR(20) NOT NULL DEFAULT 'local'")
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
                cursor.close()
        else:
            kwargs: dict[str, Any] = {"future": True}
            if os.getenv("VERCEL") == "1" or os.getenv("DB_NULL_POOL") == "1":
                kwargs["poolclass"] = NullPool
            else:
                kwargs["pool_pre_ping"] = True
            engine = create_engine(db_url, **kwargs)

        Base.metadata.create_all(engine)
        _ensure_user_oauth_columns(engine)
        _ENGINES[db_url] = engine
        _SESSIONMAKERS[db_url] = sessionmaker(bind=engine, expire_on_commit=False, future=True)
        return engine


def get_session(root_dir: str | Path) -> Session:
    db_url = get_database_url(root_dir)
    if db_url not in _SESSIONMAKERS:
        get_engine(root_dir)
    return _SESSIONMAKERS[db_url]()


def dispose_all_engines() -> None:
    with _ENGINES_LOCK:
        for eng in _ENGINES.values():
            try:
                eng.dispose()
            except Exception:
                pass
        _ENGINES.clear()
        _SESSIONMAKERS.clear()


def is_db_cache_enabled() -> bool:
    return bool(os.getenv("DATABASE_URL", "").strip())


def read_db_market_cache(
    root_dir: str | Path,
    cache_key: str,
    max_age_hours: float = 24.0,
    expected_type: type | tuple[type, ...] = (dict, list),
) -> Any | None:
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
            return data if isinstance(data, expected_type) else None
    except Exception:
        return None


def write_db_market_cache(root_dir: str | Path, cache_key: str, payload: dict[str, Any] | list[Any]) -> None:
    try:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with get_session(root_dir) as session:
            row = session.get(MarketCache, cache_key)
            if row is None:
                row = MarketCache(cache_key=cache_key, payload_json=raw, updated_at=_utcnow())
                session.add(row)
            else:
                row.payload_json = raw
                row.updated_at = _utcnow()
            session.commit()
    except Exception:
        pass


def delete_expired_db_caches(root_dir: str | Path, key_prefix: str, max_age_hours: float = 24.0) -> int:
    try:
        cutoff = _utcnow() - timedelta(hours=max_age_hours)
        with get_session(root_dir) as session:
            res = session.execute(
                delete(MarketCache).where(
                    MarketCache.cache_key.like(f"{key_prefix}%"),
                    MarketCache.updated_at < cutoff,
                )
            )
            session.commit()
            return int(res.rowcount or 0)
    except Exception:
        return 0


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
                cached = read_json_file(cache_path)
                if isinstance(cached, expected_type) and bool(cached):
                    return cached
        except Exception:
            pass
    if is_db_cache_enabled():
        db_cached = read_db_market_cache(
            root_dir,
            cache_key,
            max_age_hours=max_age_hours,
            expected_type=expected_type,
        )
        if isinstance(db_cached, expected_type) and bool(db_cached):
            if cache_path is not None:
                try:
                    write_json_file(cache_path, db_cached)
                except Exception:
                    pass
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
            cached = read_json_file(cache_path)
            if isinstance(cached, dict) and bool(cached):
                return cached
        except Exception:
            pass
    if is_db_cache_enabled():
        db_cached = read_db_market_cache(
            root_dir,
            cache_key,
            max_age_hours=max_age_hours,
            expected_type=dict,
        )
        if isinstance(db_cached, dict) and bool(db_cached):
            try:
                write_json_file(cache_path, db_cached)
            except Exception:
                pass
            return db_cached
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
        except Exception:
            pass
    if is_db_cache_enabled():
        write_db_market_cache(root_dir, cache_key, payload)
