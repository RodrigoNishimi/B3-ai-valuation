from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

BRT = timezone(timedelta(hours=-3))

_TICKER_RE = re.compile(r"^[A-Z0-9]{3,12}$")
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


def sanitize_http_url(raw: str | None) -> str:
    s = str(raw or "").strip()
    if not s or _SAFE_URL_CTRL_RE.search(s):
        return ""
    lower = s.lower()
    if lower.startswith("https://") or lower.startswith("http://"):
        return s
    return ""
