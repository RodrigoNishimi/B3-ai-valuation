from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

from backend.storage import ensure_directory, resolve_runtime_root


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


def read_db_market_cache(root_dir: str | Path, cache_key: str, max_age_hours: float = 24.0) -> dict[str, Any] | None:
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
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_db_market_cache(root_dir: str | Path, cache_key: str, payload: dict[str, Any]) -> None:
    try:
        raw = json.dumps(payload, ensure_ascii=False)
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
