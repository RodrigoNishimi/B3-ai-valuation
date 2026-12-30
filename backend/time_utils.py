from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

BRT = timezone(timedelta(hours=-3))

_TICKER_RE = re.compile(r"^[A-Z0-9]{3,12}$")
_CRYPTO_TICKER_RE = re.compile(r"^[A-Z0-9]{2,12}$")
_FIXED_INCOME_TICKER_RE = re.compile(r"^[A-Z0-9 .,+/%()_-]{2,80}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SAFE_URL_CTRL_RE = re.compile(r"[\s\x00-\x1f\x7f]")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_brt() -> datetime:
    return datetime.now(BRT)


def today_brt() -> date:
    return datetime.now(BRT).date()


def today_brt_iso() -> str:
    return today_brt().strftime("%Y-%m-%d")


def fmt_brt_datetime(dt: datetime | None = None) -> str:
    ref = dt if dt is not None else now_brt()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=BRT)
    else:
        ref = ref.astimezone(BRT)
    return ref.strftime("%d/%m/%Y %H:%M")


def sanitize_ticker(raw: str | None) -> str:
    tk = str(raw or "").strip().upper()
    if not tk or not _TICKER_RE.fullmatch(tk):
        raise ValueError("Ticker inválido.")
    return tk


def is_safe_url_ticker(raw: str | None) -> bool:
    tk = str(raw or "").strip().upper()
    return bool(tk and _CRYPTO_TICKER_RE.fullmatch(tk))


def sanitize_portfolio_ticker(raw: str | None, asset_class: str = "acao") -> str:
    s = str(raw or "").strip()
    if not s or _CTRL_RE.search(s) or ".." in s:
        raise ValueError("Ticker ou nome do ativo inválido.")
    ac = str(asset_class or "acao").strip().lower()
    if ac == "renda_fixa":
        tk = re.sub(r"\s+", " ", s).upper()
        if not _FIXED_INCOME_TICKER_RE.fullmatch(tk):
            raise ValueError("Ticker ou nome do ativo inválido.")
        return tk
    if ac == "cripto":
        tk = s.upper()
        if not _CRYPTO_TICKER_RE.fullmatch(tk):
            raise ValueError("Ticker ou nome do ativo inválido.")
        return tk
    return sanitize_ticker(s)


def sanitize_http_url(raw: str | None, *, https_only: bool = False) -> str:
    s = str(raw or "").strip()
    if not s or _SAFE_URL_CTRL_RE.search(s):
        return ""
    try:
        parsed = urlparse(s)
    except Exception:
        return ""
    allowed_schemes = ("https",) if https_only else ("http", "https")
    if parsed.scheme.lower() not in allowed_schemes:
        return ""
    if not parsed.hostname:
        return ""
    if parsed.username or parsed.password:
        return ""
    return s
