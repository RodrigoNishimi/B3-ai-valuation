from __future__ import annotations

import asyncio
import bisect
import csv
import hashlib
import io
import json as _json
import logging
import math
import os
import re
import time
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote as _url_quote

import httpx
from bs4 import BeautifulSoup

from backend.b3_importer import KNOWN_ETFS, _norm_header
from backend.database import (
    load_tiered_dict_cache,
    read_tiered_cache,
    write_tiered_cache,
)
from backend.market_data import create_async_client, get_bcb_selic
from backend.storage import read_json_file, write_json_file
from backend.time_utils import BRT, is_safe_url_ticker, now_brt, sanitize_http_url, today_brt
from backend.valuation import (
    compute_default_stock_valuations,
    format_pt_num,
    get_quant_ai_assessment,
    parse_pt_number,
)

logger = logging.getLogger("b3.portfolio")
_SORTED_KEYS_CACHE: dict[int, tuple[int, list[str]]] = {}


def _load_shared_stocks_cache(
    root_dir: str | Path,
    max_age_hours: float = 1.0,
    allow_stale_fallback: bool = False,
) -> dict[str, Any]:
    cache_path = Path(root_dir) / "data" / "stocks_cache.json"
    cached = read_tiered_cache(root_dir, cache_path, "stocks_cache", max_age_hours=max_age_hours, expected_type=dict)
    if isinstance(cached, dict):
        return cached
    if allow_stale_fallback:
        stale = read_tiered_cache(root_dir, cache_path, "stocks_cache", max_age_hours=168.0, expected_type=dict)
        if isinstance(stale, dict):
            return stale
    return {}

ASSET_CLASS_LABELS = {
    "acao": "Ações",
    "fii": "FIIs",
    "etf": "ETFs",
    "bdr": "BDRs",
    "renda_fixa": "Renda Fixa",
    "cripto": "Cripto / Outros",
}

ASSET_CLASS_COLORS = {
    "acao": "#fde68a",
    "fii": "#34d399",
    "etf": "#d8b4fe",
    "bdr": "#fb923c",
    "renda_fixa": "#7cc4fa",
    "cripto": "#fda4af",
}

GROUP_LABELS = {
    "tesouro_direto": "Tesouro Direto",
    "renda_fixa": "Renda Fixa",
    "acao": "Ações",
    "fii": "FIIs",
    "etf": "ETFs",
    "bdr": "BDRs",
    "cripto": "Criptomoedas",
}

GROUP_COLORS = {
    "tesouro_direto": "#7cc4fa",
    "renda_fixa": "#22d3ee",
    "acao": "#fde68a",
    "fii": "#34d399",
    "etf": "#d8b4fe",
    "bdr": "#fb923c",
    "cripto": "#fda4af",
}

FII_TYPE_COLORS = {
    "Fundo de Tijolo": "#f59e0b",
    "Fundo de Papel": "#38bdf8",
    "Fundo de Fundos": "#c084fc",
    "Fundo Híbrido": "#34d399",
    "Fiagro": "#84cc16",
    "Desenvolvimento": "#fb7185",
    "Outros": "#94a3b8",
}

FIXED_INCOME_TEMPLATES = [
    {"ticker": "TESOURO SELIC", "name": "Tesouro Selic (Pós-fixado)", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "SELIC", "rate": 0.05},
    {"ticker": "TESOURO IPCA+", "name": "Tesouro IPCA+ (Inflação)", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "IPCA", "rate": 6.5},
    {"ticker": "TESOURO PREFIXADO", "name": "Tesouro Prefixado", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "PREFIXADO", "rate": 13.5},
    {"ticker": "CDB 100% CDI", "name": "CDB Pós-fixado 100% CDI", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "CDI", "rate": 100.0},
    {"ticker": "LCI 90% CDI", "name": "LCI Isenta IR 90% CDI", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "CDI", "rate": 90.0, "isTaxExempt": True},
    {"ticker": "LCA 90% CDI", "name": "LCA Isenta IR 90% CDI", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "CDI", "rate": 90.0, "isTaxExempt": True},
]

CRYPTO_TEMPLATES = [
    {"ticker": "BTC", "name": "Bitcoin", "assetClass": "cripto", "sector": "Criptomoedas", "binanceSymbol": "BTCBRL"},
    {"ticker": "ETH", "name": "Ethereum", "assetClass": "cripto", "sector": "Criptomoedas", "binanceSymbol": "ETHBRL"},
    {"ticker": "SOL", "name": "Solana", "assetClass": "cripto", "sector": "Criptomoedas", "binanceSymbol": "SOLBRL"},
    {"ticker": "USDT", "name": "Tether (Dólar Digital)", "assetClass": "cripto", "sector": "Criptomoedas", "binanceSymbol": "USDTBRL"},
    {"ticker": "BNB", "name": "BNB", "assetClass": "cripto", "sector": "Criptomoedas", "binanceSymbol": "BNBBRL"},
    {"ticker": "XRP", "name": "XRP (Ripple)", "assetClass": "cripto", "sector": "Criptomoedas", "binanceSymbol": "XRPBRL"},
    {"ticker": "ADA", "name": "Cardano", "assetClass": "cripto", "sector": "Criptomoedas", "binanceSymbol": "ADABRL"},
    {"ticker": "DOGE", "name": "Dogecoin", "assetClass": "cripto", "sector": "Criptomoedas", "binanceSymbol": "DOGEBRL"},
]
CRYPTO_SYMBOLS: dict[str, dict[str, Any]] = {item["ticker"]: item for item in CRYPTO_TEMPLATES}

_SECTOR_PALETTE = [
    "#7cc4fa", "#fde68a", "#34d399", "#d8b4fe", "#fda4af", "#fb923c",
    "#2dd4bf", "#f59e0b", "#818cf8", "#84cc16", "#f472b6", "#94a3b8",
]


def _fallback_fii_classification(ticker: str, raw_sector: str = "") -> dict[str, str]:
    s = _norm_header(raw_sector or "")
    if any(k in s for k in ("logistica", "logistico", "industria", "galpoes")):
        return {"fiiType": "Fundo de Tijolo", "fiiSegment": "Logístico / Indústria / Galpões"}
    if any(k in s for k in ("shopping", "varejo")):
        return {"fiiType": "Fundo de Tijolo", "fiiSegment": "Shoppings / Varejo"}
    if any(k in s for k in ("lajes", "escritorio", "corporativ")):
        return {"fiiType": "Fundo de Tijolo", "fiiSegment": "Lajes Corporativas"}
    if "hospital" in s:
        return {"fiiType": "Fundo de Tijolo", "fiiSegment": "Hospitais"}
    if "hotel" in s:
        return {"fiiType": "Fundo de Tijolo", "fiiSegment": "Hotéis"}
    if "residencial" in s:
        return {"fiiType": "Fundo de Tijolo", "fiiSegment": "Residencial"}
    if any(k in s for k in ("titulos", "val. mob", "valores mobiliarios", "papel", "cri", "recebiveis")):
        return {"fiiType": "Fundo de Papel", "fiiSegment": "Títulos e Valores Mobiliários"}
    if "fof" in s or "fundo de fundos" in s:
        return {"fiiType": "Fundo de Fundos", "fiiSegment": "Títulos e Valores Mobiliários"}
    if "hibrid" in s:
        return {"fiiType": "Fundo Híbrido", "fiiSegment": "Híbrido"}
    if "fiagro" in s or "agro" in s:
        return {"fiiType": "Fiagro", "fiiSegment": "Agronegócio"}
    clean_seg = str(raw_sector or "").replace("FII - ", "").strip()
    if not clean_seg or clean_seg.lower() in ("fiis", "outros", "multicategoria"):
        clean_seg = "Multicategoria / Outros"
    return {"fiiType": "Outros", "fiiSegment": clean_seg}


async def get_fii_classification_map(
    root_dir: str | Path,
    fii_tickers: list[str],
    force_refresh: bool = False,
) -> dict[str, dict[str, str]]:
    clean_tks = sorted(
        {str(t or "").strip().upper() for t in fii_tickers if is_safe_url_ticker(t)}
    )[:150]
    if not clean_tks:
        return {}

    cache_path = Path(root_dir) / "data" / "fii_meta_cache.json"
    cache: dict[str, Any] = load_tiered_dict_cache(root_dir, cache_path, "fii_meta_cache", max_age_hours=720.0)
    now = time.time()
    ttl_sec = 30.0 * 86400.0  # 30 days

    to_fetch: list[str] = []
    for tk in clean_tks:
        ent = cache.get(tk)
        eff_ttl = 6.0 * 3600.0 if (isinstance(ent, dict) and ent.get("negative")) else ttl_sec
        if (
            force_refresh
            or not isinstance(ent, dict)
            or not ent.get("fiiType")
            or not ent.get("fiiSegment")
            or (now - float(ent.get("fetchedAt") or 0.0)) >= eff_ttl
        ):
            to_fetch.append(tk)

    if to_fetch:
        sem = asyncio.Semaphore(6)

        async def _fetch_one(client: httpx.AsyncClient, tk: str) -> tuple[str, dict[str, Any] | None]:
            async with sem:
                if not is_safe_url_ticker(tk):
                    return tk, None
                try:
                    safe_tk = _url_quote(tk.lower(), safe="")
                    resp = await client.get(
                        f"https://investidor10.com.br/fiis/{safe_tk}/",
                        headers={
                            "User-Agent": (
                                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"
                            )
                        },
                        timeout=8.0,
                    )
                    if resp.status_code != 200:
                        return tk, None
                    soup = BeautifulSoup(resp.text, "lxml")
                    fii_type = ""
                    fii_seg = ""
                    for cell in soup.select(".cell"):
                        name_el = cell.select_one(".name")
                        val_el = cell.select_one(".value")
                        if not name_el or not val_el:
                            continue
                        k = name_el.get_text(strip=True).upper()
                        v = val_el.get_text(strip=True)
                        if not v or v == "-":
                            continue
                        if "TIPO DE FUNDO" in k and not fii_type:
                            fii_type = v
                        elif k == "SEGMENTO" and not fii_seg:
                            fii_seg = v
                    if fii_type or fii_seg:
                        return tk, {
                            "fiiType": fii_type or "Outros",
                            "fiiSegment": fii_seg or "Outros",
                            "fetchedAt": now,
                        }
                except Exception:
                    pass
                return tk, None

        async with create_async_client(timeout=10.0) as client:
            fetched = await asyncio.gather(*[_fetch_one(client, tk) for tk in to_fetch])

        dirty = False
        for tk, info in fetched:
            if info:
                cache[tk] = info
                dirty = True
            else:
                fb = _fallback_fii_classification(tk)
                cache[tk] = {**fb, "fetchedAt": now, "negative": True}
                dirty = True
        if dirty:
            write_tiered_cache(root_dir, cache_path, "fii_meta_cache", cache)

    out: dict[str, dict[str, str]] = {}
    for tk in clean_tks:
        ent = cache.get(tk)
        if isinstance(ent, dict) and ent.get("fiiType") and ent.get("fiiSegment"):
            out[tk] = {"fiiType": str(ent["fiiType"]), "fiiSegment": str(ent["fiiSegment"])}
    return out


def _parse_iso_date(val: Any) -> date:
    s = str(val or "").strip()[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return today_brt()


async def get_bcb_macro_rates(root_dir: str | Path | None = None) -> dict[str, Any]:
    cache_path = Path(root_dir) / "data" / "bcb_macro_rates.json" if root_dir else None
    if root_dir:
        cached = read_tiered_cache(root_dir, cache_path, "bcb_macro_rates", max_age_hours=6.0, expected_type=dict)
        if isinstance(cached, dict) and cached.get("selic"):
            return cached

    selic = 13.75
    ipca_12m = 4.50
    async with create_async_client(timeout=8.0) as client:
        selic_task = get_bcb_selic(client)
        ipca_task = client.get("https://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados/ultimos/12?formato=json")
        results = await asyncio.gather(selic_task, ipca_task, return_exceptions=True)

    if isinstance(results[0], dict) and results[0].get("rate"):
        selic = float(results[0]["rate"])

    ipca_resp = results[1]
    if isinstance(ipca_resp, httpx.Response) and ipca_resp.status_code == 200:
        try:
            arr = ipca_resp.json()
            if isinstance(arr, list) and arr:
                factor = 1.0
                for item in arr:
                    v = parse_pt_number(item.get("valor"))
                    if v is not None:
                        factor *= 1.0 + v / 100.0
                ipca_12m = round((factor - 1.0) * 100.0, 2)
        except Exception as exc:
            logger.warning("BCB IPCA parse failed: %s", exc)

    cdi = round(max(0.0, selic - 0.10), 2)
    out = {
        "selic": round(selic, 2),
        "cdi": cdi,
        "ipca12m": ipca_12m,
        "updatedAt": now_brt().strftime("%d/%m/%Y"),
    }
    if root_dir:
        write_tiered_cache(root_dir, cache_path, "bcb_macro_rates", out)
    return out


async def get_fii_catalog(root_dir: str | Path, force_refresh: bool = False) -> dict[str, dict[str, Any]]:
    cache_path = Path(root_dir) / "data" / "fii_cache.json"
    if not force_refresh:
        cached = read_tiered_cache(root_dir, cache_path, "fii_cache", max_age_hours=1.0, expected_type=dict)
        if isinstance(cached, dict) and len(cached) > 50:
            return cached

    catalog: dict[str, dict[str, Any]] = {}
    try:
        async with create_async_client(timeout=18.0) as client:
            resp = await client.get("https://www.fundamentus.com.br/fii_resultado.php")
            resp.raise_for_status()
            html = resp.content.decode("latin-1", errors="replace")
        soup = BeautifulSoup(html, "lxml")
        for tr in soup.select("tbody tr"):
            tds = tr.find_all("td")
            if len(tds) < 13:
                continue
            tk = tds[0].get_text(strip=True).upper()
            if not tk:
                continue
            seg = tds[1].get_text(strip=True) or "FIIs"
            price = parse_pt_number(tds[2].get_text(strip=True))
            dy = parse_pt_number(tds[4].get_text(strip=True))
            pvp = parse_pt_number(tds[5].get_text(strip=True))
            liq = parse_pt_number(tds[7].get_text(strip=True))
            vac = parse_pt_number(tds[12].get_text(strip=True))
            catalog[tk] = {
                "ticker": tk,
                "name": f"FII {tk}",
                "assetClass": "fii",
                "sector": f"FII - {seg}" if not seg.lower().startswith("fii") else seg,
                "price": round(price, 2) if price is not None else None,
                "dy": round(dy, 2) if dy is not None else None,
                "pvp": round(pvp, 2) if pvp is not None else None,
                "liquidez": round(liq, 2) if liq is not None else None,
                "vacancia": round(vac, 2) if vac is not None else None,
            }
        if catalog:
            write_tiered_cache(root_dir, cache_path, "fii_cache", catalog)
    except Exception as exc:
        logger.warning("get_fii_catalog failed: %s", exc)
        fallback = read_tiered_cache(root_dir, cache_path, "fii_cache", max_age_hours=168.0, expected_type=dict)
        if isinstance(fallback, dict):
            return fallback
    return catalog


async def get_brapi_multi_catalog(root_dir: str | Path, force_refresh: bool = False) -> dict[str, dict[str, Any]]:
    cache_path = Path(root_dir) / "data" / "portfolio_quotes_cache.json"
    if not force_refresh:
        cached = read_tiered_cache(root_dir, cache_path, "portfolio_quotes_cache", max_age_hours=1.0, expected_type=dict)
        if isinstance(cached, dict) and len(cached) > 50:
            # Auto-heal legacy cache poisoned by the old "INVEST" ETF keyword bug
            poisoned = (
                (cached.get("MXRF11") or {}).get("assetClass") == "etf"
                or (cached.get("BTLG11") or {}).get("assetClass") == "etf"
            )
            if not poisoned:
                return cached

    catalog: dict[str, dict[str, Any]] = {}
    try:
        async with create_async_client(timeout=15.0) as client:
            r_fund, r_bdr = await asyncio.gather(
                client.get("https://brapi.dev/api/quote/list?type=fund&limit=600"),
                client.get("https://brapi.dev/api/quote/list?type=bdr&limit=600"),
                return_exceptions=True,
            )

        for typ, resp in (("fund", r_fund), ("bdr", r_bdr)):
            if not isinstance(resp, httpx.Response) or resp.status_code != 200:
                continue
            for st in resp.json().get("stocks") or []:
                tk = str(st.get("stock") or "").strip().upper()
                if not tk:
                    continue
                name = str(st.get("name") or tk).strip()
                norm_n = _norm_header(name)
                if typ == "bdr":
                    ac = "bdr"
                    sector = str(st.get("sector") or "Internacional / BDR")
                elif tk in KNOWN_ETFS or any(
                    k in norm_n
                    for k in ("fundo de indice", "classe de indice", "etf", "ishares", "index", "bova", "ivvb", "smal", "hash", "qbtc", "wrld")
                ):
                    ac = "etf"
                    sector = "ETFs"
                else:
                    ac = "fii"
                    sector = str(st.get("sector") or "FIIs")
                close_v = parse_pt_number(st.get("close"))
                catalog[tk] = {
                    "ticker": tk,
                    "name": name,
                    "assetClass": ac,
                    "sector": sector,
                    "price": round(close_v, 2) if close_v is not None else None,
                    "logo": str(st.get("logo") or ""),
                    "change": parse_pt_number(st.get("change")),
                }
        if catalog:
            write_tiered_cache(root_dir, cache_path, "portfolio_quotes_cache", catalog)
    except Exception as exc:
        logger.warning("get_brapi_multi_catalog failed: %s", exc)
        fallback = read_tiered_cache(root_dir, cache_path, "portfolio_quotes_cache", max_age_hours=168.0, expected_type=dict)
        if isinstance(fallback, dict):
            return fallback
    return catalog


TESOURO_CSV_URL = (
    "https://www.tesourotransparente.gov.br/ckan/dataset/"
    "df56aa42-484a-4a59-8184-7676580c81e3/resource/"
    "796d2059-14e9-44e3-80c9-2d9e30b405c1/download/precotaxatesourodireto.csv"
)


def _normalize_tesouro_key(name: str) -> str:
    return _norm_header(name).upper()


def _tesouro_row_keys(tipo: str, yr_str: str) -> tuple[str, ...]:
    keys = [_normalize_tesouro_key(f"{tipo} {yr_str}")]
    if yr_str.isdigit():
        yr_num = int(yr_str)
        tipo_norm = _norm_header(tipo)
        if "renda+" in tipo_norm and "aposentadoria" in tipo_norm:
            keys.append(_normalize_tesouro_key(f"{tipo} {yr_num - 19}"))
            keys.append(_normalize_tesouro_key(f"Tesouro Renda+ {yr_num - 19}"))
        elif "educa+" in tipo_norm:
            keys.append(_normalize_tesouro_key(f"{tipo} {yr_num - 4}"))
    return tuple(dict.fromkeys(k for k in keys if k))


def _lookup_tesouro_bond(
    tesouro_catalog: dict[str, dict[str, Any]],
    ticker: str,
    name: str = "",
) -> dict[str, Any] | None:
    if not tesouro_catalog:
        return None
    for cand in (ticker, name):
        key = _normalize_tesouro_key(cand)
        if key and key in tesouro_catalog:
            return tesouro_catalog[key]
    return None


async def get_tesouro_direto_catalog(
    root_dir: str | Path,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    cache_path = Path(root_dir) / "data" / "tesouro_cache.json"
    if not force_refresh:
        cached = read_tiered_cache(root_dir, cache_path, "tesouro_cache", max_age_hours=1.0, expected_type=dict)
        if isinstance(cached, dict) and len(cached) > 10:
            return cached

    catalog: dict[str, dict[str, Any]] = {}
    try:
        async with create_async_client(timeout=15.0) as client:
            async with client.stream("GET", TESOURO_CSV_URL) as resp:
                resp.raise_for_status()
                line_count = 0
                async for raw_line in resp.aiter_lines():
                    line = raw_line.strip().lstrip("\ufeff")
                    if not line:
                        continue
                    line_count += 1
                    if line_count == 1:
                        continue  # header
                    parts = line.split(";")
                    if len(parts) < 8:
                        if line_count >= 650:
                            break
                        continue
                    tipo, venc, dt_base, tx_c_s, tx_v_s, pu_c_s, pu_v_s, _pu_b_s = [p.strip() for p in parts[:8]]
                    venc_parts = venc.split("/")
                    if len(venc_parts) != 3:
                        continue
                    yr_str = venc_parts[2]
                    iso_venc = f"{yr_str}-{venc_parts[1]}-{venc_parts[0]}"
                    row_keys = _tesouro_row_keys(tipo, yr_str)
                    key = row_keys[0]
                    if key not in catalog:
                        pu_v = parse_pt_number(pu_v_s)
                        if pu_v is None or pu_v <= 0:
                            continue
                        pu_c = parse_pt_number(pu_c_s)
                        tx_c = parse_pt_number(tx_c_s)
                        tx_v = parse_pt_number(tx_v_s)
                        entry = {
                            "name": f"{tipo} {yr_str}",
                            "tipo": tipo,
                            "maturityDate": iso_venc,
                            "maturityLabel": venc,
                            "baseDate": dt_base,
                            "puCompra": round(pu_c, 2) if pu_c is not None else None,
                            "puVenda": round(pu_v, 2),
                            "taxaCompra": round(tx_c, 2) if tx_c is not None else None,
                            "taxaVenda": round(tx_v, 2) if tx_v is not None else None,
                        }
                        catalog[key] = entry
                        for alias_k in row_keys[1:]:
                            catalog.setdefault(alias_k, entry)
                    if line_count >= 650:
                        break
        if catalog:
            write_tiered_cache(root_dir, cache_path, "tesouro_cache", catalog)
    except Exception as exc:
        logger.warning("get_tesouro_direto_catalog failed: %s", exc)
        fallback = read_tiered_cache(root_dir, cache_path, "tesouro_cache", max_age_hours=168.0, expected_type=dict)
        if isinstance(fallback, dict):
            return fallback
    return catalog


async def get_tesouro_direto_history(
    root_dir: str | Path,
    bond_tickers: list[str] | dict[str, set[str] | list[str] | str],
    earliest_date: date | None = None,
    force_refresh: bool = False,
) -> dict[str, dict[str, float]]:
    aliases_by_tk: dict[str, set[str]] = {}
    if isinstance(bond_tickers, dict):
        for raw_tk, raw_aliases in bond_tickers.items():
            tk = str(raw_tk or "").strip().upper()
            if not tk:
                continue
            al_set = aliases_by_tk.setdefault(tk, set())
            nk = _normalize_tesouro_key(tk)
            if nk:
                al_set.add(nk)
            if isinstance(raw_aliases, str):
                items_iter: list[str] = [raw_aliases]
            else:
                items_iter = list(raw_aliases or [])
            for a in items_iter:
                na = _normalize_tesouro_key(str(a or ""))
                if na:
                    al_set.add(na)
    else:
        for raw_tk in bond_tickers or []:
            tk = str(raw_tk or "").strip().upper()
            if not tk:
                continue
            nk = _normalize_tesouro_key(tk)
            if nk:
                aliases_by_tk.setdefault(tk, set()).add(nk)

    if not aliases_by_tk:
        return {}

    cache_path = Path(root_dir) / "data" / "tesouro_history_cache.json"
    cache: dict[str, Any] = load_tiered_dict_cache(root_dir, cache_path, "tesouro_history_cache", max_age_hours=72.0)
    now = time.time()
    ttl_sec = 12.0 * 3600.0
    effective_earliest = max(earliest_date or (today_brt() - timedelta(days=365 * 6)), date(2002, 1, 1))
    earliest_iso = effective_earliest.strftime("%Y-%m-%d")

    to_fetch: list[str] = []
    for tk in sorted(aliases_by_tk.keys()):
        entry = cache.get(tk)
        if (
            force_refresh
            or not isinstance(entry, dict)
            or (now - float(entry.get("fetchedAt") or 0.0)) >= ttl_sec
            or not isinstance(entry.get("series"), dict)
            or str(entry.get("earliestDate") or "9999-12-31") > earliest_iso
        ):
            to_fetch.append(tk)

    if to_fetch:
        key_to_tickers: dict[str, set[str]] = defaultdict(set)
        for tk in to_fetch:
            for k in aliases_by_tk[tk]:
                key_to_tickers[k].add(tk)

        cutoff_iso = (effective_earliest - timedelta(days=14)).strftime("%Y-%m-%d")
        fetched: dict[str, dict[str, float]] = {tk: {} for tk in to_fetch}
        row_keys_cache: dict[tuple[str, str], tuple[str, ...]] = {}
        rows_seen = 0
        older_streak = 0
        stream_ok = False

        try:
            async with create_async_client(timeout=60.0) as client:
                async with client.stream("GET", TESOURO_CSV_URL) as resp:
                    resp.raise_for_status()
                    line_count = 0
                    async for raw_line in resp.aiter_lines():
                        line = raw_line.strip().lstrip("\ufeff")
                        if not line:
                            continue
                        line_count += 1
                        if line_count > 300_000:
                            break
                        if line_count == 1:
                            continue
                        parts = line.split(";")
                        if len(parts) < 8:
                            continue
                        rows_seen += 1
                        tipo, venc, dt_base, _tx_c, _tx_v, _pu_c, pu_v_s, _pu_b = [p.strip() for p in parts[:8]]
                        if len(dt_base) != 10 or dt_base[2] != "/" or dt_base[5] != "/":
                            continue
                        iso_base = f"{dt_base[6:10]}-{dt_base[3:5]}-{dt_base[0:2]}"
                        if iso_base < cutoff_iso:
                            older_streak += 1
                            if older_streak >= 300:
                                break
                            continue
                        older_streak = 0

                        venc_parts = venc.split("/")
                        if len(venc_parts) != 3:
                            continue
                        yr_str = venc_parts[2]
                        rk_id = (tipo, yr_str)
                        row_keys = row_keys_cache.get(rk_id)
                        if row_keys is None:
                            row_keys = _tesouro_row_keys(tipo, yr_str)
                            row_keys_cache[rk_id] = row_keys

                        matched_tks: set[str] = set()
                        for rk in row_keys:
                            tks = key_to_tickers.get(rk)
                            if tks:
                                matched_tks.update(tks)
                        if not matched_tks:
                            continue

                        pu_v = parse_pt_number(pu_v_s)
                        if pu_v is None or pu_v <= 0:
                            continue
                        pu_r = round(pu_v, 2)
                        for tk in matched_tks:
                            fetched[tk].setdefault(iso_base, pu_r)
            stream_ok = True
        except Exception:
            pass

        if stream_ok and rows_seen > 0:
            for tk in to_fetch:
                cache[tk] = {
                    "fetchedAt": now,
                    "earliestDate": earliest_iso,
                    "series": fetched.get(tk, {}),
                }
            write_tiered_cache(root_dir, cache_path, "tesouro_history_cache", cache)

    out: dict[str, dict[str, float]] = {}
    for tk in aliases_by_tk:
        entry = cache.get(tk)
        if isinstance(entry, dict) and isinstance(entry.get("series"), dict):
            out[tk] = entry["series"]
        else:
            out[tk] = {}
    return out


def _round_asset_price(val: float) -> float:
    return round(val, 4 if 0.0 < abs(val) < 1.0 else 2)


async def get_crypto_quotes_brl(
    root_dir: str | Path,
    symbols: list[str] | None = None,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    cache_path = Path(root_dir) / "data" / "crypto_quotes_cache.json"
    cache = load_tiered_dict_cache(root_dir, cache_path, "crypto_quotes_cache", max_age_hours=24.0)
    now = time.time()
    ttl_sec = 300.0  # 5 min

    req_syms = [s.strip().upper() for s in (symbols or list(CRYPTO_SYMBOLS.keys())) if is_safe_url_ticker(s)]
    req_syms = list(dict.fromkeys(req_syms))[:150]
    cached_items: dict[str, dict[str, Any]] = cache.get("items") if isinstance(cache.get("items"), dict) else {}
    cache_fresh = (not force_refresh) and ((now - float(cache.get("fetchedAt") or 0.0)) < ttl_sec)

    out: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for sym in req_syms:
        ent = cached_items.get(sym)
        if cache_fresh and isinstance(ent, dict) and float(ent.get("price") or 0.0) > 0:
            out[sym] = ent
        else:
            missing.append(sym)

    if not missing:
        return out

    fetched: dict[str, dict[str, Any]] = {}
    is_vercel = os.getenv("VERCEL") == "1"
    async with create_async_client(timeout=8.0) as client:
        # 1) Primary: Binance batch BRL pairs (skip on Vercel US edge where Binance returns HTTP 451)
        if not is_vercel:
            binance_pairs = [f"{s}BRL" for s in missing]
            if binance_pairs:
                try:
                    url = "https://api.binance.com/api/v3/ticker/price?symbols=" + _url_quote(
                        _json.dumps(binance_pairs, separators=(",", ":"))
                    )
                    resp = await client.get(url, timeout=8.0)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, list):
                            for row in data:
                                pair = str(row.get("symbol") or "").upper()
                                if not pair.endswith("BRL"):
                                    continue
                                tk = pair[:-3]
                                price = parse_pt_number(row.get("price"))
                                if price is None or price <= 0:
                                    continue
                                meta = CRYPTO_SYMBOLS.get(tk) or {}
                                fetched[tk] = {
                                    "ticker": tk,
                                    "name": str(meta.get("name") or tk),
                                    "price": _round_asset_price(price),
                                    "sector": "Criptomoedas",
                                    "dy": None,
                                    "pvp": None,
                                    "logo": "",
                                    "source": "binance_brl",
                                }
                except Exception:
                    pass

        # 2) Fallback per missing symbol: Mercado Bitcoin -> AwesomeAPI
        still_missing = [s for s in missing if s not in fetched]

        async def _fallback_one(tk: str) -> tuple[str, dict[str, Any] | None]:
            if not is_safe_url_ticker(tk):
                return tk, None
            safe_tk = _url_quote(tk, safe="")
            meta = CRYPTO_SYMBOLS.get(tk) or {}
            name = str(meta.get("name") or tk)
            # Mercado Bitcoin
            try:
                r = await client.get(f"https://www.mercadobitcoin.net/api/{safe_tk}/ticker/", timeout=6.0)
                if r.status_code == 200:
                    price = parse_pt_number(((r.json() or {}).get("ticker") or {}).get("last"))
                    if price is not None and price > 0:
                        return tk, {
                            "ticker": tk,
                            "name": name,
                            "price": _round_asset_price(price),
                            "sector": "Criptomoedas",
                            "dy": None,
                            "pvp": None,
                            "logo": "",
                            "source": "mercado_bitcoin",
                        }
            except Exception:
                pass
            # AwesomeAPI
            try:
                r = await client.get(f"https://economia.awesomeapi.com.br/json/last/{safe_tk}-BRL", timeout=6.0)
                if r.status_code == 200:
                    key = f"{tk}BRL"
                    price = parse_pt_number(((r.json() or {}).get(key) or {}).get("bid"))
                    if price is not None and price > 0:
                        return tk, {
                            "ticker": tk,
                            "name": name,
                            "price": _round_asset_price(price),
                            "sector": "Criptomoedas",
                            "dy": None,
                            "pvp": None,
                            "logo": "",
                            "source": "awesomeapi",
                        }
            except Exception:
                pass
            return tk, None

        if still_missing:
            fb_results = await asyncio.gather(*[_fallback_one(tk) for tk in still_missing])
            for tk, info in fb_results:
                if info:
                    fetched[tk] = info

    if fetched:
        merged_items = dict(cached_items)
        merged_items.update(fetched)
        write_tiered_cache(root_dir, cache_path, "crypto_quotes_cache", {"fetchedAt": now, "items": merged_items})
        out.update(fetched)

    # Return stale cached entries if network failed completely for any symbol
    for sym in missing:
        if sym not in out and isinstance(cached_items.get(sym), dict) and float(cached_items[sym].get("price") or 0.0) > 0:
            out[sym] = cached_items[sym]
    return out


async def search_assets(
    root_dir: str | Path,
    query: str,
    limit: int = 15,
    asset_class: str | None = None,
) -> list[dict[str, Any]]:
    q = str(query or "").strip().upper()
    ac_filter = str(asset_class or "").strip().lower()

    if not q:
        if ac_filter == "cripto":
            try:
                c_quotes = await get_crypto_quotes_brl(root_dir)
            except Exception:
                c_quotes = {}
            items = []
            for tpl in CRYPTO_TEMPLATES:
                tk = tpl["ticker"]
                qinfo = c_quotes.get(tk) or {}
                items.append(
                    {
                        "ticker": tk,
                        "name": tpl["name"],
                        "assetClass": "cripto",
                        "sector": tpl.get("sector") or "Criptomoedas",
                        "price": qinfo.get("price"),
                    }
                )
            return items[:limit]
        if ac_filter == "renda_fixa":
            return list(FIXED_INCOME_TEMPLATES[:limit])
        return []

    stocks_cache = _load_shared_stocks_cache(root_dir, max_age_hours=1.0, allow_stale_fallback=True)
    fii_cat, brapi_cat, td_cat = await asyncio.gather(
        get_fii_catalog(root_dir),
        get_brapi_multi_catalog(root_dir),
        get_tesouro_direto_catalog(root_dir),
    )

    seen: set[str] = set()
    matches: list[tuple[int, dict[str, Any]]] = []

    def _score_add(item: dict[str, Any]) -> None:
        tk = str(item.get("ticker") or "").upper()
        name = str(item.get("name") or "")
        key = f"{item.get('assetClass')}:{tk}"
        if not tk or key in seen:
            return
        hay = f"{tk} {name.upper()}"
        if q not in hay:
            return
        seen.add(key)
        rank = 0 if tk == q else (1 if tk.startswith(q) else 2)
        matches.append((rank, item))

    # Cryptocurrencies (BTC, ETH, SOL, etc.) with live BRL price when matching
    matched_cryptos = [
        tpl
        for tpl in CRYPTO_TEMPLATES
        if q in f"{tpl['ticker']} {tpl['name'].upper()}"
    ]
    crypto_quotes: dict[str, dict[str, Any]] = {}
    if matched_cryptos:
        try:
            crypto_quotes = await get_crypto_quotes_brl(
                root_dir,
                symbols=[t["ticker"] for t in matched_cryptos],
            )
        except Exception:
            crypto_quotes = {}
    for tpl in matched_cryptos:
        tk = tpl["ticker"]
        qinfo = crypto_quotes.get(tk) or {}
        _score_add(
            {
                "ticker": tk,
                "name": tpl["name"],
                "assetClass": "cripto",
                "sector": tpl.get("sector") or "Criptomoedas",
                "price": qinfo.get("price"),
            }
        )

    # Active Tesouro Direto bonds with official PU
    seen_td_names: set[str] = set()
    for info in td_cat.values():
        nm = str(info.get("name") or "")
        if not nm or nm in seen_td_names:
            continue
        seen_td_names.add(nm)
        tipo_norm = _norm_header(info.get("tipo") or "")
        idx = "IPCA" if ("ipca" in tipo_norm or "renda+" in tipo_norm or "educa+" in tipo_norm) else ("SELIC" if "selic" in tipo_norm else "PREFIXADO")
        _score_add(
            {
                "ticker": nm.upper(),
                "name": nm,
                "assetClass": "renda_fixa",
                "sector": f"Renda Fixa ({idx})",
                "price": info.get("puVenda"),
                "indexer": idx,
                "rate": info.get("taxaVenda"),
            }
        )

    # Fixed income templates first when matching
    for tpl in FIXED_INCOME_TEMPLATES:
        _score_add(tpl)

    # Stocks
    for s in stocks_cache.get("stocks") or []:
        _score_add(
            {
                "ticker": s["ticker"],
                "name": s.get("companyName") or s["ticker"],
                "assetClass": "acao",
                "sector": s.get("segmentoLabel") or "Outros",
                "price": s.get("price"),
                "dy": s.get("dy"),
            }
        )

    # FIIs (enriched with Brapi name if present)
    for tk, f in fii_cat.items():
        br = brapi_cat.get(tk) or {}
        _score_add(
            {
                "ticker": tk,
                "name": br.get("name") or f.get("name") or tk,
                "assetClass": "fii",
                "sector": f.get("sector") or "FIIs",
                "price": f.get("price") or br.get("price"),
                "dy": f.get("dy"),
            }
        )

    # Brapi ETFs, extra FIIs & BDRs
    for tk, br in brapi_cat.items():
        _score_add(
            {
                "ticker": tk,
                "name": br.get("name") or tk,
                "assetClass": br.get("assetClass") or "fii",
                "sector": br.get("sector") or "Outros",
                "price": br.get("price"),
                "dy": None,
            }
        )

    matches.sort(
        key=lambda pair: (
            pair[0],
            0 if (ac_filter and pair[1].get("assetClass") == ac_filter) else 1,
            len(pair[1]["ticker"]),
            pair[1]["ticker"],
        )
    )
    return [pair[1] for pair in matches[:limit]]


async def _fetch_yahoo_quote_quick(client: httpx.AsyncClient, tk: str) -> dict[str, Any] | None:
    if not is_safe_url_ticker(tk):
        return None
    try:
        safe_tk = _url_quote(tk.strip().upper(), safe="")
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{safe_tk}.SA"
        resp = await client.get(url, params={"interval": "1d", "range": "5d"}, timeout=8.0)
        resp.raise_for_status()
        meta = resp.json()["chart"]["result"][0]["meta"]
        price = parse_pt_number(meta.get("regularMarketPrice"))
        if price is None or price <= 0:
            return None
        return {
            "ticker": tk,
            "price": round(price, 2),
            "name": str(meta.get("shortName") or meta.get("longName") or tk),
        }
    except Exception:
        return None


async def fetch_live_quotes_for_tickers(
    root_dir: str | Path,
    tickers: list[str],
    force_refresh: bool = False,
    crypto_tickers: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    stocks_cache = _load_shared_stocks_cache(root_dir, max_age_hours=1.0, allow_stale_fallback=False)
    stale_stocks_cache = stocks_cache if stocks_cache else _load_shared_stocks_cache(root_dir, max_age_hours=168.0, allow_stale_fallback=True)
    stocks_by_tk = {s["ticker"]: s for s in (stocks_cache.get("stocks") or [])}
    stale_stocks_by_tk = {s["ticker"]: s for s in (stale_stocks_cache.get("stocks") or [])}
    fii_cat, brapi_cat = await asyncio.gather(
        get_fii_catalog(root_dir, force_refresh=force_refresh),
        get_brapi_multi_catalog(root_dir, force_refresh=force_refresh),
    )

    yahoo_cache_path = Path(root_dir) / "data" / "yahoo_quotes_cache.json"
    yahoo_cache = load_tiered_dict_cache(root_dir, yahoo_cache_path, "yahoo_quotes_cache", max_age_hours=24.0)
    now_ts = time.time()

    crypto_set = {c.strip().upper() for c in (crypto_tickers or set()) if c and c.strip()}
    quotes: dict[str, dict[str, Any]] = {}
    need_yahoo: list[str] = []
    need_crypto: list[str] = []

    for raw_tk in set(t.strip().upper() for t in tickers if t and t.strip()):
        if raw_tk in CRYPTO_SYMBOLS or raw_tk in crypto_set:
            if is_safe_url_ticker(raw_tk):
                need_crypto.append(raw_tk)
            continue

        st = stocks_by_tk.get(raw_tk)
        st_stale = stale_stocks_by_tk.get(raw_tk)
        fii = fii_cat.get(raw_tk)
        br = brapi_cat.get(raw_tk)

        if st:
            quotes[raw_tk] = {
                "ticker": raw_tk,
                "name": st.get("companyName") or raw_tk,
                "price": float(st.get("price") or 0.0),
                "sector": st.get("segmentoLabel") or "Outros",
                "dy": st.get("dy"),
                "pvp": st.get("pvp"),
                "logo": st.get("logo") or "",
                "source": "stocks_cache",
            }
            if force_refresh and is_safe_url_ticker(raw_tk):
                need_yahoo.append(raw_tk)
        elif fii:
            quotes[raw_tk] = {
                "ticker": raw_tk,
                "name": (br.get("name") if br else None) or fii.get("name") or raw_tk,
                "price": float(fii.get("price") or (br.get("price") if br else 0.0) or 0.0),
                "sector": fii.get("sector") or "FIIs",
                "dy": fii.get("dy"),
                "pvp": fii.get("pvp"),
                "logo": (br.get("logo") if br else "") or "",
                "source": "fundamentus_fii",
            }
            if (force_refresh or quotes[raw_tk]["price"] <= 0) and is_safe_url_ticker(raw_tk):
                need_yahoo.append(raw_tk)
        elif br and br.get("price"):
            quotes[raw_tk] = {
                "ticker": raw_tk,
                "name": br.get("name") or raw_tk,
                "price": float(br.get("price") or 0.0),
                "sector": br.get("sector") or ("ETFs" if br.get("assetClass") == "etf" else "Outros"),
                "dy": None,
                "pvp": None,
                "logo": br.get("logo") or "",
                "source": "brapi",
            }
            if force_refresh and is_safe_url_ticker(raw_tk):
                need_yahoo.append(raw_tk)
        else:
            if st_stale:
                quotes[raw_tk] = {
                    "ticker": raw_tk,
                    "name": st_stale.get("companyName") or raw_tk,
                    "price": float(st_stale.get("price") or 0.0),
                    "sector": st_stale.get("segmentoLabel") or "Outros",
                    "dy": st_stale.get("dy"),
                    "pvp": st_stale.get("pvp"),
                    "logo": st_stale.get("logo") or "",
                    "source": "stocks_cache_stale",
                }
            if is_safe_url_ticker(raw_tk):
                need_yahoo.append(raw_tk)

    if need_crypto:
        crypto_res = await get_crypto_quotes_brl(root_dir, symbols=need_crypto, force_refresh=force_refresh)
        quotes.update(crypto_res)

    if need_yahoo:
        to_fetch_y: list[str] = []
        for tk in need_yahoo:
            y_ent = yahoo_cache.get(tk) if not force_refresh else None
            if isinstance(y_ent, dict):
                eff_ttl = 1800.0 if y_ent.get("negative") else 3600.0
                if (now_ts - float(y_ent.get("fetchedAt") or 0.0)) < eff_ttl:
                    if not y_ent.get("negative") and float(y_ent.get("price") or 0.0) > 0:
                        if tk in quotes:
                            quotes[tk]["price"] = float(y_ent["price"])
                            quotes[tk]["source"] = "yahoo_live_cache"
                        else:
                            quotes[tk] = {
                                "ticker": tk,
                                "name": str(y_ent.get("name") or tk),
                                "price": float(y_ent["price"]),
                                "sector": "",
                                "dy": None,
                                "pvp": None,
                                "logo": "",
                                "source": "yahoo_live_cache",
                            }
                    continue
            to_fetch_y.append(tk)

        if to_fetch_y:
            y_sem = asyncio.Semaphore(6)

            async def _fetch_y_limited(client: httpx.AsyncClient, tk: str) -> tuple[str, dict[str, Any] | None]:
                async with y_sem:
                    return tk, await _fetch_yahoo_quote_quick(client, tk)

            async with create_async_client(timeout=8.0) as client:
                res_list = await asyncio.gather(*[_fetch_y_limited(client, tk) for tk in to_fetch_y])
            y_dirty = False
            for tk, y in res_list:
                if y:
                    yahoo_cache[tk] = {
                        "fetchedAt": now_ts,
                        "price": y["price"],
                        "name": y["name"],
                        "negative": False,
                    }
                    y_dirty = True
                    if tk in quotes:
                        quotes[tk]["price"] = y["price"]
                        quotes[tk]["source"] = "yahoo_live"
                    else:
                        quotes[tk] = {
                            "ticker": tk,
                            "name": y["name"],
                            "price": y["price"],
                            "sector": "",
                            "dy": None,
                            "pvp": None,
                            "logo": "",
                            "source": "yahoo_live",
                        }
                else:
                    yahoo_cache[tk] = {"fetchedAt": now_ts, "price": None, "name": tk, "negative": True}
                    y_dirty = True
            if y_dirty:
                write_tiered_cache(root_dir, yahoo_cache_path, "yahoo_quotes_cache", yahoo_cache)

    return quotes


def _annual_rate_for_fixed_income(indexer: str, rate: float, macro_rates: dict[str, Any]) -> float:
    idx = (indexer or "CDI").strip().upper()
    selic = float(macro_rates.get("selic") or 13.75)
    cdi = float(macro_rates.get("cdi") or max(0.0, selic - 0.10))
    ipca = float(macro_rates.get("ipca12m") or 4.50)

    if idx == "CDI":
        return (rate / 100.0) * (cdi / 100.0)
    if idx == "IPCA":
        return (1.0 + ipca / 100.0) * (1.0 + rate / 100.0) - 1.0
    if idx == "SELIC":
        return (selic + rate) / 100.0
    if idx == "PREFIXADO":
        return rate / 100.0
    return 0.0


def _regressive_ir_rate(days: int, is_tax_exempt: bool) -> float:
    if is_tax_exempt:
        return 0.0
    if days <= 180:
        return 0.225
    if days <= 360:
        return 0.20
    if days <= 720:
        return 0.175
    return 0.15


def compute_fixed_income_position(
    tx_list: list[dict[str, Any]],
    macro_rates: dict[str, Any],
    as_of: date | None = None,
    market_pu: float | None = None,
    market_rate: float | None = None,
    market_base_date: str | None = None,
) -> dict[str, Any]:
    ref_date = as_of or today_brt()
    ordered = sorted(tx_list, key=lambda t: (str(t.get("date") or ""), str(t.get("id") or "")))
    lots: list[dict[str, Any]] = []
    realized_gain = 0.0

    for tx in ordered:
        op = str(tx.get("operation") or "compra").lower()
        qty = float(parse_pt_number(tx.get("quantity")) or 1.0)
        unit_p = float(parse_pt_number(tx.get("unitPrice")) or 0.0)
        fees = float(parse_pt_number(tx.get("fees")) or 0.0)
        amount = qty * unit_p + (fees if op in ("compra", "aplicacao") else 0.0)
        tx_date = _parse_iso_date(tx.get("date"))
        indexer = str(tx.get("indexer") or "CDI").upper()
        parsed_rate = parse_pt_number(tx.get("rate"))
        default_rate = 100.0 if indexer == "CDI" else 0.0
        rate = float(parsed_rate if parsed_rate is not None else default_rate)
        mat_str = str(tx.get("maturityDate") or "").strip()
        mat_date = _parse_iso_date(mat_str) if mat_str else None
        is_exempt = bool(tx.get("isTaxExempt"))
        manual_val = parse_pt_number(tx.get("manualCurrentValue"))

        if op in ("compra", "aplicacao"):
            lots.append(
                {
                    "date": tx_date,
                    "qty": qty,
                    "unitPrice": unit_p,
                    "principal": amount,
                    "indexer": indexer,
                    "rate": rate,
                    "maturityDate": mat_date,
                    "isTaxExempt": is_exempt,
                    "manualCurrentValue": manual_val,
                }
            )
        elif op in ("venda", "resgate"):
            use_unit_fifo = (
                (market_pu is not None)
                or any("TESOURO" in str(t.get("ticker") or "").upper() for t in ordered)
                or (abs(qty - 1.0) > 1e-6)
            )
            if use_unit_fifo:
                rem_qty = qty
                while rem_qty > 1e-8 and lots:
                    lot = lots[0]
                    if lot["qty"] <= 1e-8:
                        lots.pop(0)
                        continue
                    sell_q = min(lot["qty"], rem_qty)
                    sold_principal = lot["principal"] * (sell_q / lot["qty"])
                    fee_share = fees * (sell_q / qty) if qty > 0 else 0.0
                    realized_gain += (sell_q * unit_p - fee_share) - sold_principal
                    lot["principal"] -= sold_principal
                    lot["qty"] -= sell_q
                    rem_qty -= sell_q
                    if lot["qty"] <= 1e-8:
                        lots.pop(0)
            else:
                total_redemption = qty * unit_p
                rem = total_redemption
                while rem > 0.001 and lots:
                    lot = lots[0]
                    fee_share = fees * (min(lot["principal"], rem) / total_redemption) if total_redemption > 0 else 0.0
                    if lot["principal"] <= rem:
                        sold_p = lot["principal"]
                        # Estimate accrued principal proportion on full lot redemption
                        end_dt = min(tx_date, lot["maturityDate"]) if lot["maturityDate"] else tx_date
                        days_held = max(0, (end_dt - lot["date"]).days)
                        ann = _annual_rate_for_fixed_income(lot["indexer"], lot["rate"], macro_rates)
                        gross_est = sold_p * math.pow(1.0 + ann, days_held / 365.0)
                        realized_gain += (gross_est - fee_share) - sold_p
                        rem -= sold_p
                        lots.pop(0)
                    else:
                        realized_gain -= fee_share
                        lot["principal"] -= rem
                        rem = 0.0

    total_qty = sum(lot["qty"] for lot in lots)
    total_invested = sum(lot["principal"] for lot in lots)
    avg_price = (total_invested / total_qty) if total_qty > 1e-8 else total_invested
    total_gross = 0.0
    total_ir = 0.0
    label_indexer = ""
    label_rate = 0.0
    is_exempt_any = False
    has_manual = any(lot["indexer"] == "MANUAL" and lot["manualCurrentValue"] is not None for lot in lots)
    use_market_pu = (market_pu is not None and market_pu > 0) and not has_manual

    for lot in lots:
        end_date = min(ref_date, lot["maturityDate"]) if lot["maturityDate"] else ref_date
        days = max(0, (end_date - lot["date"]).days)
        principal = lot["principal"]
        label_indexer = lot["indexer"]
        label_rate = lot["rate"]
        is_exempt_any = lot["isTaxExempt"]

        if lot["indexer"] == "MANUAL" and lot["manualCurrentValue"] is not None:
            gross = float(lot["manualCurrentValue"])
        elif use_market_pu:
            gross = lot["qty"] * float(market_pu)
        else:
            ann_rate = _annual_rate_for_fixed_income(lot["indexer"], lot["rate"], macro_rates)
            gross = principal * math.pow(1.0 + ann_rate, days / 365.0)
        gain = max(0.0, gross - principal)
        ir = gain * _regressive_ir_rate(days, lot["isTaxExempt"])
        total_gross += gross
        total_ir += ir

    net_value = total_gross - total_ir
    if use_market_pu:
        unit_current_price = float(market_pu)
        current_value = total_gross
        market_source = "tesouro_direto"
    else:
        current_value = net_value
        unit_current_price = (net_value / total_qty) if total_qty > 1e-8 else net_value
        market_source = "compounding"

    return {
        "quantity": round(total_qty, 6),
        "avgPrice": round(avg_price, 2),
        "currentPrice": round(unit_current_price, 2),
        "currentValue": round(current_value, 2),
        "invested": round(total_invested, 2),
        "grossValue": round(total_gross, 2),
        "netValue": round(net_value, 2),
        "estimatedIr": round(total_ir, 2),
        "grossGain": round(total_gross - total_invested, 2),
        "netGain": round(net_value - total_invested, 2),
        "realizedGain": round(realized_gain, 2),
        "indexer": label_indexer or "CDI",
        "rate": label_rate,
        "isTaxExempt": is_exempt_any,
        "active": total_invested > 0.01 and total_qty > 1e-6,
        "marketSource": market_source,
        "marketBaseDate": market_base_date or "",
        "marketRate": market_rate,
    }


def _get_holding_group_key(asset_class: str, ticker: str, name: str = "", market_source: str = "") -> str:
    ac = str(asset_class or "acao").strip().lower()
    if ac == "renda_fixa":
        hay = f"{ticker or ''} {name or ''}".upper()
        if market_source == "tesouro_direto" or "TESOURO" in hay:
            return "tesouro_direto"
        return "renda_fixa"
    return ac


def _lookup_price_on_date(series: dict[str, float], dt_str: str, fallback: float) -> float:
    if not series:
        return fallback
    direct = series.get(dt_str)
    if direct is not None and direct > 0:
        return float(direct)
    sid = id(series)
    cached = _SORTED_KEYS_CACHE.get(sid)
    if cached is None or cached[0] != len(series):
        if len(_SORTED_KEYS_CACHE) > 256:
            _SORTED_KEYS_CACHE.clear()
        keys = sorted(series.keys())
        _SORTED_KEYS_CACHE[sid] = (len(series), keys)
    else:
        keys = cached[1]
    idx = bisect.bisect_right(keys, dt_str) - 1
    if idx >= 0:
        return float(series[keys[idx]])
    # Avoid look-ahead bias when caller provides a valid trade/fallback price
    if fallback > 0:
        return fallback
    return float(series[keys[0]]) if keys else fallback


def _interpolate_log_price(
    first_dt: date,
    first_p: float,
    end_dt: date,
    end_p: float,
    target_dt: date,
) -> float:
    if first_p <= 0 or end_p <= 0:
        return max(0.0, end_p or first_p)
    total_days = (end_dt - first_dt).days
    if total_days <= 0:
        return end_p
    elapsed = max(0, min(total_days, (target_dt - first_dt).days))
    frac = elapsed / total_days
    return first_p * math.pow(end_p / first_p, frac)


async def _fetch_yahoo_chart(client: httpx.AsyncClient, symbol: str, y_rng: str, timeout: float = 12.0) -> dict[str, float]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range={y_rng}"
    resp = await client.get(url, timeout=timeout)
    resp.raise_for_status()
    res = resp.json()["chart"]["result"][0]
    ts = res.get("timestamp") or []
    closes = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    series: dict[str, float] = {}
    for t_val, c_val in zip(ts, closes):
        if c_val is None:
            continue
        try:
            fv = float(c_val)
        except (TypeError, ValueError):
            continue
        if fv > 0 and not math.isnan(fv):
            dt_s = datetime.fromtimestamp(int(t_val), tz=timezone.utc).strftime("%Y-%m-%d")
            series[dt_s] = round(fv, 4)
    return series


async def get_portfolio_price_history(
    root_dir: str | Path,
    tickers: list[str],
    earliest_date: date | None = None,
    force_refresh: bool = False,
    crypto_tickers: set[str] | None = None,
) -> dict[str, dict[str, float]]:
    clean_tks = sorted({str(t or "").strip().upper() for t in tickers if is_safe_url_ticker(t)})[:150]
    if not clean_tks:
        return {}

    crypto_set = {c.strip().upper() for c in (crypto_tickers or set()) if c and c.strip()}
    cache_path = Path(root_dir) / "data" / "portfolio_history_cache.json"
    cache: dict[str, Any] = load_tiered_dict_cache(root_dir, cache_path, "portfolio_history_cache", max_age_hours=72.0)
    now = time.time()
    ttl_sec = 12.0 * 3600.0
    use_10y = bool(earliest_date and (today_brt() - earliest_date).days > 1750)
    rng = "10y" if use_10y else "5y"

    to_fetch: list[str] = []
    for tk in clean_tks:
        is_crypto = tk in CRYPTO_SYMBOLS or tk in crypto_set
        entry = cache.get(tk)
        eff_ttl = 6.0 * 3600.0 if (isinstance(entry, dict) and entry.get("negative")) else ttl_sec
        if (
            force_refresh
            or not isinstance(entry, dict)
            or (now - float(entry.get("fetchedAt") or 0.0)) >= eff_ttl
            or not isinstance(entry.get("series"), dict)
            or (not is_crypto and use_10y and not entry.get("negative") and entry.get("range") != "10y")
        ):
            to_fetch.append(tk)

    if to_fetch:
        hist_sem = asyncio.Semaphore(6)
        is_vercel = os.getenv("VERCEL") == "1"

        async def _fetch_one(client: httpx.AsyncClient, tk: str) -> tuple[str, dict[str, float]]:
            async with hist_sem:
                if tk in CRYPTO_SYMBOLS or tk in crypto_set:
                    if not is_safe_url_ticker(tk):
                        return tk, {}
                    safe_tk = _url_quote(tk, safe="")
                    # 1) Primary: Binance daily klines in BRL (skip on Vercel US edge where Binance returns HTTP 451)
                    if not is_vercel:
                        try:
                            url = "https://api.binance.com/api/v3/klines"
                            resp = await client.get(url, params={"symbol": f"{tk}BRL", "interval": "1d", "limit": 1000}, timeout=10.0)
                            if resp.status_code == 200:
                                rows = resp.json()
                                if isinstance(rows, list) and rows:
                                    series: dict[str, float] = {}
                                    for row in rows:
                                        if not isinstance(row, list) or len(row) < 5:
                                            continue
                                        fv = parse_pt_number(row[4])
                                        if fv is not None and fv > 0:
                                            dt_s = datetime.fromtimestamp(int(row[0]) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
                                            series[dt_s] = round(fv, 4)
                                    if series:
                                        return tk, series
                        except Exception as exc:
                            logger.warning("Binance klines failed for %s: %s", tk, exc)
                    # 2) Fallback: Yahoo {tk}-USD * BRL=X
                    try:
                        usd_s, fx_s = await asyncio.gather(
                            _fetch_yahoo_chart(client, f"{safe_tk}-USD", rng, timeout=10.0),
                            _fetch_yahoo_chart(client, "BRL=X", rng, timeout=10.0),
                        )
                        if usd_s and fx_s:
                            last_fx = 0.0
                            series = {}
                            for dt_s in sorted(usd_s.keys()):
                                fx = fx_s.get(dt_s) or _lookup_price_on_date(fx_s, dt_s, last_fx)
                                if fx > 0:
                                    last_fx = fx
                                    series[dt_s] = round(usd_s[dt_s] * fx, 4)
                            if series:
                                return tk, series
                    except Exception as exc:
                        logger.warning("Yahoo crypto history failed for %s: %s", tk, exc)
                    return tk, {}

                try:
                    series = await _fetch_yahoo_chart(client, f"{_url_quote(tk, safe='')}.SA", rng, timeout=10.0)
                    return tk, series
                except Exception as exc:
                    logger.warning("Yahoo history failed for %s: %s", tk, exc)
                    return tk, {}

        async with create_async_client(timeout=12.0) as client:
            fetched = await asyncio.gather(*[_fetch_one(client, tk) for tk in to_fetch])

        dirty = False
        for tk, series in fetched:
            if series:
                cache[tk] = {"fetchedAt": now, "range": rng, "series": series}
                dirty = True
            else:
                prev = cache.get(tk)
                prev_series = prev.get("series") if (isinstance(prev, dict) and isinstance(prev.get("series"), dict)) else {}
                cache[tk] = {"fetchedAt": now, "range": rng, "series": prev_series, "negative": True}
                dirty = True
        if dirty:
            write_tiered_cache(root_dir, cache_path, "portfolio_history_cache", cache)

    out: dict[str, dict[str, float]] = {}
    for tk in clean_tks:
        entry = cache.get(tk)
        if isinstance(entry, dict) and isinstance(entry.get("series"), dict):
            out[tk] = entry["series"]
        else:
            out[tk] = {}
    return out


BENCHMARK_META = [
    {"key": "cdi", "label": "CDI", "color": "#fbbf24", "source": "BCB SGS 4391"},
    {"key": "ipca", "label": "IPCA", "color": "#4ade80", "source": "BCB SGS 433"},
    {"key": "ifix", "label": "IFIX", "color": "#22d3ee", "source": "Investidor10 / B3"},
    {"key": "ibov", "label": "IBOV", "color": "#fb923c", "source": "Yahoo ^BVSP"},
    {"key": "ivvb11", "label": "IVVB11", "color": "#c084fc", "source": "Yahoo IVVB11.SA"},
]


def _prev_month_ym(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    m -= 1
    if m == 0:
        m = 12
        y -= 1
    return f"{y:04d}-{m:02d}"


def _calendar_months_between(start_ym: str, end_ym: str) -> list[str]:
    sy, sm = int(start_ym[:4]), int(start_ym[5:7])
    ey, em = int(end_ym[:4]), int(end_ym[5:7])
    out: list[str] = []
    y, m = sy, sm
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


def _daily_closes_to_monthly_returns(daily_map: dict[str, float]) -> dict[str, float]:
    if not daily_map:
        return {}
    month_last: dict[str, tuple[str, float]] = {}
    for dt_s, val in daily_map.items():
        if len(dt_s) < 7:
            continue
        try:
            fv = float(val)
        except (TypeError, ValueError):
            continue
        if fv <= 0 or math.isnan(fv):
            continue
        ym = dt_s[:7]
        prev = month_last.get(ym)
        if prev is None or dt_s > prev[0]:
            month_last[ym] = (dt_s, fv)
    ordered = sorted(month_last.keys())
    out: dict[str, float] = {}
    for idx in range(1, len(ordered)):
        prev_ym = ordered[idx - 1]
        cur_ym = ordered[idx]
        p_val = month_last[prev_ym][1]
        c_val = month_last[cur_ym][1]
        if p_val > 0:
            out[cur_ym] = round(((c_val / p_val) - 1.0) * 100.0, 4)
    return out


async def get_benchmarks_history(
    root_dir: str | Path,
    earliest_date: date | None = None,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    cache_path = Path(root_dir) / "data" / "benchmarks_cache.json"
    cache: dict[str, Any] = load_tiered_dict_cache(root_dir, cache_path, "benchmarks_cache", max_age_hours=72.0)
    cached_items: dict[str, dict[str, Any]] = cache.get("items") if isinstance(cache.get("items"), dict) else {}
    now = time.time()
    ttl_sec = 12.0 * 3600.0

    ref_today = today_brt()
    min_allowed = ref_today - timedelta(days=3600)
    raw_start = (earliest_date - timedelta(days=45)) if earliest_date else (ref_today - timedelta(days=365 * 5))
    start_dt = max(min_allowed, min(raw_start, ref_today - timedelta(days=365 * 5)))
    needed_start_ym = start_dt.strftime("%Y-%m")

    has_all = all(
        isinstance(cached_items.get(m["key"]), dict)
        and isinstance(cached_items[m["key"]].get("monthlyReturns"), dict)
        and bool(cached_items[m["key"]]["monthlyReturns"])
        for m in BENCHMARK_META
    )
    has_core = all(
        isinstance(cached_items.get(k), dict)
        and isinstance(cached_items[k].get("monthlyReturns"), dict)
        and bool(cached_items[k]["monthlyReturns"])
        for k in ("cdi", "ibov")
    )
    cache_age = now - float(cache.get("fetchedAt") or 0.0)
    if (
        not force_refresh
        and str(cache.get("startYm") or "9999-99") <= needed_start_ym
        and ((has_all and cache_age < ttl_sec) or (has_core and cache_age < 3600.0))
    ):
        return {
            m["key"]: {
                "key": m["key"],
                "label": m["label"],
                "color": m["color"],
                "source": str((cached_items.get(m["key"]) or {}).get("source") or m["source"]),
                "monthlyReturns": dict((cached_items.get(m["key"]) or {}).get("monthlyReturns") or {}),
            }
            for m in BENCHMARK_META
        }

    start_br = start_dt.strftime("%d/%m/%Y")
    end_br = ref_today.strftime("%d/%m/%Y")
    y_rng = "10y"

    async def _fetch_bcb_monthly(client: httpx.AsyncClient, series_id: int) -> dict[str, float]:
        url = (
            f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{series_id}/dados"
            f"?formato=json&dataInicial={start_br}&dataFinal={end_br}"
        )
        resp = await client.get(url, timeout=15.0)
        resp.raise_for_status()
        arr = resp.json()
        out: dict[str, float] = {}
        if isinstance(arr, list):
            for item in arr:
                dt_s = str(item.get("data") or "").strip()
                if len(dt_s) != 10 or dt_s[2] != "/" or dt_s[5] != "/":
                    continue
                ym = f"{dt_s[6:10]}-{dt_s[3:5]}"
                v = parse_pt_number(item.get("valor"))
                if v is not None:
                    out[ym] = round(float(v), 4)
        return out

    async def _fetch_yahoo_daily(client: httpx.AsyncClient, symbol: str) -> dict[str, float]:
        return await _fetch_yahoo_chart(client, symbol, y_rng, timeout=15.0)

    async def _fetch_ifix(client: httpx.AsyncClient) -> tuple[dict[str, float], str]:
        try:
            resp = await client.get(
                "https://investidor10.com.br/api/indices/cotacoes/22/3650",
                timeout=15.0,
            )
            if resp.status_code == 200:
                rows = resp.json()
                if isinstance(rows, list) and rows:
                    daily: dict[str, float] = {}
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        dt_s = str(row.get("last_update") or "").strip().replace("\\/", "/")
                        if len(dt_s) != 10 or dt_s[2] != "/" or dt_s[5] != "/":
                            continue
                        iso = f"{dt_s[6:10]}-{dt_s[3:5]}-{dt_s[0:2]}"
                        pv = parse_pt_number(row.get("points"))
                        if pv is not None and pv > 0:
                            daily[iso] = round(float(pv), 4)
                    monthly = _daily_closes_to_monthly_returns(daily)
                    if monthly:
                        return monthly, "Investidor10 / B3"
        except Exception:
            pass
        # Fallback: XFIX11 ETF on Yahoo Finance
        try:
            daily_fb = await _fetch_yahoo_daily(client, "XFIX11.SA")
            monthly_fb = _daily_closes_to_monthly_returns(daily_fb)
            if monthly_fb:
                return monthly_fb, "Yahoo XFIX11.SA (proxy)"
        except Exception:
            pass
        return {}, "Investidor10 / B3"

    fetched_map: dict[str, tuple[dict[str, float], str]] = {}
    async with create_async_client(timeout=15.0) as client:
        r_cdi, r_ipca, r_ifix, r_ibov, r_ivvb = await asyncio.gather(
            _fetch_bcb_monthly(client, 4391),
            _fetch_bcb_monthly(client, 433),
            _fetch_ifix(client),
            _fetch_yahoo_daily(client, "^BVSP"),
            _fetch_yahoo_daily(client, "IVVB11.SA"),
            return_exceptions=True,
        )

    if isinstance(r_cdi, dict) and r_cdi:
        fetched_map["cdi"] = (r_cdi, "BCB SGS 4391")
    if isinstance(r_ipca, dict) and r_ipca:
        fetched_map["ipca"] = (r_ipca, "BCB SGS 433")
    if isinstance(r_ifix, tuple) and r_ifix[0]:
        fetched_map["ifix"] = r_ifix
    if isinstance(r_ibov, dict) and r_ibov:
        m_ibov = _daily_closes_to_monthly_returns(r_ibov)
        if m_ibov:
            fetched_map["ibov"] = (m_ibov, "Yahoo ^BVSP")
    if isinstance(r_ivvb, dict) and r_ivvb:
        m_ivvb = _daily_closes_to_monthly_returns(r_ivvb)
        if m_ivvb:
            fetched_map["ivvb11"] = (m_ivvb, "Yahoo IVVB11.SA")

    merged_items: dict[str, dict[str, Any]] = {}
    for m in BENCHMARK_META:
        k = m["key"]
        if k in fetched_map:
            monthly_rets, src = fetched_map[k]
            merged_items[k] = {"source": src, "monthlyReturns": monthly_rets}
        elif isinstance(cached_items.get(k), dict) and isinstance(cached_items[k].get("monthlyReturns"), dict):
            merged_items[k] = {
                "source": str(cached_items[k].get("source") or m["source"]),
                "monthlyReturns": dict(cached_items[k]["monthlyReturns"]),
            }
        else:
            merged_items[k] = {"source": m["source"], "monthlyReturns": {}}

    if fetched_map:
        write_tiered_cache(
            root_dir,
            cache_path,
            "benchmarks_cache",
            {"fetchedAt": now, "startYm": needed_start_ym, "items": merged_items},
        )

    return {
        m["key"]: {
            "key": m["key"],
            "label": m["label"],
            "color": m["color"],
            "source": merged_items[m["key"]]["source"],
            "monthlyReturns": merged_items[m["key"]]["monthlyReturns"],
        }
        for m in BENCHMARK_META
    }


def compute_asset_twr(
    asset_txs: list[dict[str, Any]],
    asset_divs: list[dict[str, Any]],
    price_series: dict[str, float] | None,
    current_price: float,
    as_of: date | None = None,
) -> float:
    """Rentabilidade Ponderada pelo Tempo (TWR / Sistema de Cotas) para um ativo."""
    ref_date = as_of or today_brt()
    today_str = ref_date.strftime("%Y-%m-%d")
    series = price_series or {}

    events: dict[str, dict[str, Any]] = defaultdict(lambda: {"txs": [], "div": 0.0})
    first_dt: date | None = None
    first_p = 0.0
    for t in sorted(asset_txs, key=lambda x: (str(x.get("date") or ""), str(x.get("id") or ""))):
        dt_s = str(t.get("date") or "")[:10]
        if not dt_s or dt_s > today_str:
            continue
        events[dt_s]["txs"].append(t)
        up = float(parse_pt_number(t.get("unitPrice")) or 0.0)
        if first_dt is None and up > 0:
            first_dt = _parse_iso_date(dt_s)
            first_p = up
    for d in asset_divs:
        dt_s = str(d.get("payDate") or "")[:10]
        val = float(parse_pt_number(d.get("netValue")) or 0.0)
        if dt_s and dt_s <= today_str and val > 0:
            events[dt_s]["div"] += val

    if not events:
        return 0.0
    events[today_str]  # ensure valuation date is evaluated

    quota_price = 1.0
    quotas = 0.0
    qty = 0.0
    last_price = current_price if current_price > 0 else first_p

    for dt_s in sorted(events.keys()):
        if dt_s > today_str:
            break
        ev = events[dt_s]
        trade_prices = [
            float(parse_pt_number(t.get("unitPrice")) or 0.0)
            for t in ev["txs"]
            if str(t.get("operation") or "").lower() in ("compra", "venda", "aplicacao", "resgate")
            and float(parse_pt_number(t.get("unitPrice")) or 0.0) > 0
        ]
        if dt_s == today_str and current_price > 0:
            p = float(current_price)
        elif trade_prices:
            p = sum(trade_prices) / len(trade_prices)
        elif series:
            p = _lookup_price_on_date(series, dt_s, last_price)
        elif first_dt is not None and first_p > 0 and current_price > 0:
            p = _interpolate_log_price(first_dt, first_p, ref_date, current_price, _parse_iso_date(dt_s))
        else:
            p = last_price
        if p <= 0:
            p = last_price
        last_price = p

        # 1) Mark-to-market before cashflows + include dividends paid on dt_s
        div_val = float(ev["div"])
        if quotas > 1e-12 and qty > 1e-12 and p > 0:
            equity_before = qty * p + div_val
            quota_price = equity_before / quotas
            if div_val > 0 and quota_price > 0:
                quotas = max(0.0, (qty * p) / quota_price)

        # 2) Process transactions (cashflows) at current quota_price
        for t in ev["txs"]:
            op = str(t.get("operation") or "compra").lower()
            q = float(parse_pt_number(t.get("quantity")) or 0.0)
            up = float(parse_pt_number(t.get("unitPrice")) or 0.0)
            fees = float(parse_pt_number(t.get("fees")) or 0.0)
            if op in ("compra", "aplicacao"):
                cf = q * (up if up > 0 else p) + fees
                if quota_price > 0 and cf > 0:
                    quotas += cf / quota_price
                qty += q
            elif op in ("venda", "resgate"):
                sell_q = min(qty, q)
                qty -= sell_q
                if qty <= 1e-12:
                    qty = 0.0
                    quotas = 0.0
                elif quota_price > 0 and p > 0:
                    quotas = max(0.0, (qty * p) / quota_price)
            elif op == "bonificacao":
                qty += q
                if up > 0 and quota_price > 0:
                    quotas += (q * up) / quota_price
            elif op == "fracao":
                qty = max(0.0, qty - q)
                if qty <= 1e-12:
                    qty = 0.0
                    quotas = 0.0
            elif op in ("desdobramento", "grupamento") and q > 0:
                qty *= q

    if math.isnan(quota_price) or math.isinf(quota_price):
        return 0.0
    return round((quota_price - 1.0) * 100.0, 2)


def compute_group_twr(
    group_txs: list[dict[str, Any]],
    group_divs: list[dict[str, Any]],
    price_history: dict[str, dict[str, float]] | None,
    current_prices: dict[str, float],
    as_of: date | None = None,
) -> float:
    """Rentabilidade Ponderada pelo Tempo (TWR / Sistema de Cotas) consolidada do grupo."""
    if not group_txs:
        return 0.0
    ref_date = as_of or today_brt()
    today_str = ref_date.strftime("%Y-%m-%d")
    hist = price_history or {}

    # Build smooth interpolation endpoints for assets without Yahoo history (e.g. Tesouro Direto / RF)
    anchors: dict[str, tuple[date, float, date, float]] = {}
    tx_by_tk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in sorted(group_txs, key=lambda x: (str(x.get("date") or ""), str(x.get("id") or ""))):
        tk = str(t.get("ticker") or "").strip().upper()
        if tk:
            tx_by_tk[tk].append(t)

    for tk, tlist in tx_by_tk.items():
        first_buy = next(
            (t for t in tlist if str(t.get("operation") or "").lower() in ("compra", "aplicacao") and float(parse_pt_number(t.get("unitPrice")) or 0.0) > 0),
            None,
        )
        if not first_buy:
            continue
        f_dt = _parse_iso_date(first_buy.get("date"))
        f_p = float(parse_pt_number(first_buy.get("unitPrice")) or 0.0)
        if tk in current_prices and current_prices[tk] > 0:
            anchors[tk] = (f_dt, f_p, ref_date, float(current_prices[tk]))
        else:
            last_sale = next(
                (t for t in reversed(tlist) if float(parse_pt_number(t.get("unitPrice")) or 0.0) > 0),
                None,
            )
            if last_sale:
                anchors[tk] = (f_dt, f_p, _parse_iso_date(last_sale.get("date")), float(parse_pt_number(last_sale.get("unitPrice")) or 0.0))

    events: dict[str, dict[str, Any]] = defaultdict(lambda: {"txs": [], "div": 0.0})
    for t in sorted(group_txs, key=lambda x: (str(x.get("date") or ""), str(x.get("id") or ""))):
        dt_s = str(t.get("date") or "")[:10]
        if dt_s:
            events[dt_s]["txs"].append(t)
    for d in group_divs:
        dt_s = str(d.get("payDate") or "")[:10]
        val = float(parse_pt_number(d.get("netValue")) or 0.0)
        if dt_s and val > 0:
            events[dt_s]["div"] += val
    events[today_str]

    qtys: dict[str, float] = defaultdict(float)
    last_p: dict[str, float] = {}
    quota_price = 1.0
    quotas = 0.0

    for dt_s in sorted(events.keys()):
        ev = events[dt_s]
        dt_obj = _parse_iso_date(dt_s)

        # Trade prices on dt_s take priority for assets traded today
        traded_p: dict[str, float] = {}
        for t in ev["txs"]:
            tk = str(t.get("ticker") or "").strip().upper()
            op = str(t.get("operation") or "").lower()
            up = float(parse_pt_number(t.get("unitPrice")) or 0.0)
            if tk and op in ("compra", "venda", "aplicacao", "resgate") and up > 0:
                traded_p[tk] = up
                last_p[tk] = up

        # 1) Mark-to-market group equity BEFORE cashflows + add dividends
        eq = 0.0
        for tk, q in qtys.items():
            if q <= 1e-12:
                continue
            if dt_s == today_str and tk in current_prices and current_prices[tk] > 0:
                p = float(current_prices[tk])
            elif tk in traded_p:
                p = traded_p[tk]
            elif hist.get(tk):
                p = _lookup_price_on_date(hist[tk], dt_s, last_p.get(tk, 0.0))
            elif tk in anchors:
                f_dt, f_p, e_dt, e_p = anchors[tk]
                p = _interpolate_log_price(f_dt, f_p, e_dt, e_p, dt_obj)
            else:
                p = last_p.get(tk, 0.0)
            if p > 0:
                last_p[tk] = p
                eq += q * p

        div_val = float(ev["div"])
        if quotas > 1e-12 and eq > 0:
            quota_price = (eq + div_val) / quotas
            if div_val > 0 and quota_price > 0:
                quotas = max(0.0, eq / quota_price)

        # 2) Process cashflows
        for t in ev["txs"]:
            tk = str(t.get("ticker") or "").strip().upper()
            if not tk:
                continue
            op = str(t.get("operation") or "compra").lower()
            q = float(parse_pt_number(t.get("quantity")) or 0.0)
            up = float(parse_pt_number(t.get("unitPrice")) or 0.0)
            fees = float(parse_pt_number(t.get("fees")) or 0.0)
            if op in ("compra", "aplicacao"):
                cf = q * (up if up > 0 else last_p.get(tk, 0.0)) + fees
                if quota_price > 0 and cf > 0:
                    quotas += cf / quota_price
                qtys[tk] += q
            elif op in ("venda", "resgate"):
                sell_q = min(qtys[tk], q)
                cf = sell_q * (up if up > 0 else last_p.get(tk, 0.0)) - fees
                qtys[tk] -= sell_q
                if sum(v for v in qtys.values() if v > 1e-12) <= 1e-12:
                    quotas = 0.0
                elif quota_price > 0 and cf > 0:
                    quotas = max(0.0, quotas - cf / quota_price)
            elif op == "bonificacao":
                qtys[tk] += q
                if up > 0 and quota_price > 0:
                    quotas += (q * up) / quota_price
            elif op == "fracao":
                qtys[tk] = max(0.0, qtys[tk] - q)
            elif op in ("desdobramento", "grupamento") and q > 0:
                qtys[tk] *= q

    if math.isnan(quota_price) or math.isinf(quota_price):
        return 0.0
    return round((quota_price - 1.0) * 100.0, 2)


def compute_holdings_from_ledger(
    transactions: list[dict[str, Any]],
    dividends: list[dict[str, Any]],
    quotes_map: dict[str, dict[str, Any]],
    macro_rates: dict[str, Any],
    stocks_by_ticker: dict[str, dict[str, Any]] | None = None,
    as_of: date | None = None,
    tesouro_catalog: dict[str, dict[str, Any]] | None = None,
    price_history: dict[str, dict[str, float]] | None = None,
    saved_projections: dict[str, dict[str, Any]] | None = None,
    fii_meta: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    stocks_map = stocks_by_ticker or {}
    td_map = tesouro_catalog or {}
    hist_map = price_history or {}
    proj_map = saved_projections or {}
    fii_meta_map = fii_meta or {}
    ref_date = as_of or today_brt()
    cut_12m = ref_date - timedelta(days=365)

    # Group dividends by ticker
    div_total_by_tk: dict[str, float] = {}
    div_12m_by_tk: dict[str, float] = {}
    divs_by_tk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in dividends:
        tk = str(d.get("ticker") or "").strip().upper()
        val = float(parse_pt_number(d.get("netValue")) or 0.0)
        if not tk or val <= 0:
            continue
        divs_by_tk[tk].append(d)
        div_total_by_tk[tk] = div_total_by_tk.get(tk, 0.0) + val
        if _parse_iso_date(d.get("payDate")) >= cut_12m:
            div_12m_by_tk[tk] = div_12m_by_tk.get(tk, 0.0) + val

    # Group transactions by (assetClass, ticker)
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for tx in transactions:
        ac = str(tx.get("assetClass") or "acao").strip().lower()
        tk = str(tx.get("ticker") or "").strip().upper()
        if not tk:
            continue
        groups.setdefault((ac, tk), []).append(tx)

    holdings: list[dict[str, Any]] = []
    for (ac, tk), tx_list in groups.items():
        if ac == "renda_fixa":
            last_tx = sorted(tx_list, key=lambda t: str(t.get("date") or ""))[-1]
            td = _lookup_tesouro_bond(td_map, tk, str(last_tx.get("name") or ""))
            fi = compute_fixed_income_position(
                tx_list,
                macro_rates,
                as_of=ref_date,
                market_pu=(td["puVenda"] if td else None),
                market_rate=(td["taxaVenda"] if td else None),
                market_base_date=(td["baseDate"] if td else None),
            )
            if not fi["active"]:
                continue
            cap_gain = round(fi["currentValue"] - fi["invested"], 2)
            gain_pct = round((cap_gain / fi["invested"]) * 100.0, 2) if fi["invested"] > 0 else 0.0
            total_ret = round(cap_gain + fi["realizedGain"], 2)
            total_ret_pct = round((total_ret / fi["invested"]) * 100.0, 2) if fi["invested"] > 0 else 0.0
            eff_rate = td["taxaVenda"] if (td and td.get("taxaVenda") is not None) else fi["rate"]
            ann_rate = _annual_rate_for_fixed_income(fi["indexer"], eff_rate, macro_rates)
            proj_div = round(fi["netValue"] * ann_rate * (1.0 if fi["isTaxExempt"] else 0.85), 2)
            holdings.append(
                {
                    "ticker": tk,
                    "name": str(last_tx.get("name") or tk),
                    "assetClass": "renda_fixa",
                    "assetClassLabel": ASSET_CLASS_LABELS["renda_fixa"],
                    "sector": str(last_tx.get("sector") or f"Renda Fixa ({fi['indexer']})"),
                    "quantity": fi["quantity"],
                    "avgPrice": fi["avgPrice"],
                    "currentPrice": fi["currentPrice"],
                    "grossValue": fi["grossValue"],
                    "netValue": fi["netValue"],
                    "invested": fi["invested"],
                    "currentValue": fi["currentValue"],
                    "estimatedIr": fi["estimatedIr"],
                    "capitalGain": cap_gain,
                    "capitalGainPct": gain_pct,
                    "realizedGain": fi["realizedGain"],
                    "dividendsTotal": 0.0,
                    "dividends12m": 0.0,
                    "totalReturn": total_ret,
                    "totalReturnPct": total_ret_pct,
                    "twrPct": compute_asset_twr(tx_list, [], hist_map.get(tk), fi["currentPrice"], as_of=ref_date),
                    "yocPct": 0.0,
                    "dy": round(ann_rate * 100.0, 2),
                    "projectedAnnualDividend": proj_div,
                    "weightPct": 0.0,
                    "indexer": fi["indexer"],
                    "rate": eff_rate,
                    "isTaxExempt": fi["isTaxExempt"],
                    "marketSource": fi["marketSource"],
                    "marketBaseDate": fi["marketBaseDate"],
                    "marketRate": fi["marketRate"],
                    "maturityDate": (td["maturityLabel"] if td else str(last_tx.get("maturityDate") or "")),
                    "valuation": None,
                }
            )
            continue

        # Variable income: chronological weighted average price
        ordered = sorted(tx_list, key=lambda t: (str(t.get("date") or ""), str(t.get("id") or "")))
        qty = 0.0
        cost = 0.0
        realized = 0.0
        last_price = 0.0
        custom_sector = ""
        custom_name = ""

        for tx in ordered:
            op = str(tx.get("operation") or "compra").lower()
            tx_q = float(parse_pt_number(tx.get("quantity")) or 0.0)
            tx_p = float(parse_pt_number(tx.get("unitPrice")) or 0.0)
            tx_f = float(parse_pt_number(tx.get("fees")) or 0.0)
            if tx.get("sector"):
                custom_sector = str(tx["sector"]).strip()
            if tx.get("name"):
                custom_name = str(tx["name"]).strip()
            if tx_p > 0:
                last_price = tx_p

            if op in ("compra", "aplicacao"):
                qty += tx_q
                cost += tx_q * tx_p + tx_f
            elif op in ("venda", "resgate"):
                if qty > 0:
                    avg_p = cost / qty
                    sell_q = min(qty, tx_q)
                    realized += (sell_q * tx_p - tx_f) - (sell_q * avg_p)
                    cost -= sell_q * avg_p
                    qty -= sell_q
                    if qty < 1e-12:
                        qty = 0.0
                        cost = 0.0
            elif op == "bonificacao":
                qty += tx_q
                cost += tx_q * tx_p
            elif op == "fracao":
                qty = max(0.0, qty - tx_q)
                if qty < 1e-12:
                    qty = 0.0
                    cost = 0.0
            elif op in ("desdobramento", "grupamento"):
                # quantity stores ratio/factor (e.g. 2.0 for 2:1 split, 0.1 for 10:1 reverse split)
                if tx_q > 0 and qty > 0:
                    qty *= tx_q

        if qty <= 1e-12:
            continue

        avg_price = cost / qty if qty > 0 else 0.0
        q_info = quotes_map.get(tk) or {}
        cur_price = float(q_info.get("price") or 0.0)
        if cur_price <= 0:
            cur_price = last_price if last_price > 0 else avg_price

        current_val = qty * cur_price
        cap_gain = current_val - cost
        cap_gain_pct = (cap_gain / cost) * 100.0 if cost > 0 else 0.0
        div_tot = div_total_by_tk.get(tk, 0.0)
        div_12m = div_12m_by_tk.get(tk, 0.0)
        total_ret = cap_gain + div_tot + realized
        total_ret_pct = (total_ret / cost) * 100.0 if cost > 0 else 0.0
        yoc_pct = (div_12m / cost) * 100.0 if cost > 0 else 0.0

        dy_val = parse_pt_number(q_info.get("dy"))
        pvp_val = parse_pt_number(q_info.get("pvp"))
        proj_div = (current_val * (dy_val / 100.0)) if (dy_val is not None and dy_val > 0) else div_12m

        default_sector = (
            "ETFs" if ac == "etf" else ("BDRs / Internacional" if ac == "bdr" else ("FIIs" if ac == "fii" else ("Cripto" if ac == "cripto" else "Outros")))
        )
        raw_sector = str(q_info.get("sector") or default_sector)
        fii_type = None
        fii_segment = None
        if ac == "fii":
            meta_f = fii_meta_map.get(tk) or _fallback_fii_classification(tk, raw_sector)
            fii_type = str(meta_f.get("fiiType") or "Outros")
            fii_segment = str(meta_f.get("fiiSegment") or "Outros")
            sector = custom_sector or fii_segment
        else:
            sector = custom_sector or raw_sector
        name = str(q_info.get("name") or custom_name or tk)

        val_info = None
        if ac == "acao" and tk in stocks_map:
            st = stocks_map[tk]
            dv = compute_default_stock_valuations(st)
            qa = get_quant_ai_assessment(st, selic=float(macro_rates.get("selic") or 13.75), valuations=dv)

            # Preço Teto Projetivo (Barsi) — respeita premissas salvas em user_state.json
            saved_p = proj_map.get(tk) if isinstance(proj_map.get(tk), dict) else None
            shares = float(parse_pt_number(st.get("numeroPapeis")) or 0.0)
            lpa = float(parse_pt_number(st.get("lpa")) or 0.0)
            st_price = float(parse_pt_number(st.get("price")) or cur_price or 0.0)
            if saved_p:
                raw_dy = parse_pt_number(saved_p.get("dyTarget"))
                raw_po = parse_pt_number(saved_p.get("payout"))
                raw_gr = parse_pt_number(saved_p.get("growth"))
                raw_lp = parse_pt_number(saved_p.get("lucroProj"))
                dy_target = float(raw_dy) if (raw_dy is not None and raw_dy > 0) else 9.0
                payout = float(raw_po) if (raw_po is not None and raw_po >= 0) else 80.0
                growth = float(raw_gr) if raw_gr is not None else 0.0
                lucro_proj = float(raw_lp) if (raw_lp is not None and raw_lp > 0) else (round(shares * lpa) if (shares > 0 and lpa > 0) else 0.0)
                proj_saved = True
            else:
                dy_target = 9.0
                payout = 80.0
                growth = 0.0
                lucro_proj = round(shares * lpa) if (shares > 0 and lpa > 0) else 0.0
                proj_saved = False

            if shares > 0 and lucro_proj > 0:
                proj_dpa: float | None = ((lucro_proj * (1.0 + growth / 100.0)) * (payout / 100.0)) / shares
            elif not proj_saved and lpa > 0:
                proj_dpa = (lpa * (1.0 + growth / 100.0)) * (payout / 100.0)
            else:
                proj_dpa = None

            proj_price = round(proj_dpa / (dy_target / 100.0), 2) if (proj_dpa is not None and proj_dpa > 0 and dy_target > 0) else None
            proj_margin = (
                round(((proj_price - st_price) / st_price) * 100.0, 2)
                if (proj_price is not None and st_price > 0)
                else None
            )

            val_info = {
                "bazinPrice": dv.get("bazinPrice"),
                "grahamPrice": dv.get("grahamPrice"),
                "dcfPrice": dv.get("dcfPrice"),
                "dcfUpside": dv.get("dcfUpside"),
                "projectivePrice": proj_price,
                "projectiveMargin": proj_margin,
                "projectiveSaved": proj_saved,
                "lynchRatio": dv.get("lynchRatio"),
                "aiScore": qa["score"],
                "consensusCount": qa["consensusCount"],
            }

        logo_url = sanitize_http_url(str(q_info.get("logo") or ""))
        if not logo_url and ac == "acao" and re.match(r"^[A-Z]{4}\d{1,2}$", tk):
            logo_url = f"https://icons.brapi.dev/icons/{tk}.svg"

        holdings.append(
            {
                "ticker": tk,
                "name": name,
                "assetClass": ac,
                "assetClassLabel": ASSET_CLASS_LABELS.get(ac, ac),
                "sector": sector,
                "logo": logo_url,
                "quantity": round(qty, 10),
                "avgPrice": _round_asset_price(avg_price),
                "currentPrice": _round_asset_price(cur_price),
                "invested": round(cost, 2),
                "currentValue": round(current_val, 2),
                "capitalGain": round(cap_gain, 2),
                "capitalGainPct": round(cap_gain_pct, 2),
                "realizedGain": round(realized, 2),
                "dividendsTotal": round(div_tot, 2),
                "dividends12m": round(div_12m, 2),
                "totalReturn": round(total_ret, 2),
                "totalReturnPct": round(total_ret_pct, 2),
                "twrPct": compute_asset_twr(ordered, divs_by_tk.get(tk, []), hist_map.get(tk), cur_price, as_of=ref_date),
                "yocPct": round(yoc_pct, 2),
                "dy": round(dy_val, 2) if dy_val is not None else None,
                "pvp": round(pvp_val, 2) if pvp_val is not None else None,
                "projectedAnnualDividend": round(proj_div, 2),
                "weightPct": 0.0,
                "fiiType": fii_type,
                "fiiSegment": fii_segment,
                "valuation": val_info,
            }
        )

    total_val = sum(h["currentValue"] for h in holdings)
    if total_val > 0:
        for h in holdings:
            h["weightPct"] = round((h["currentValue"] / total_val) * 100.0, 2)

    holdings.sort(key=lambda h: h["currentValue"], reverse=True)
    return holdings


JCP_IR_RATE = 0.175  # 17,5% IR na fonte em JCP (LC 224/2025)


def _parse_br_date_str(val: Any) -> date | None:
    s = str(val or "").strip()
    if not s or s.lower() in ("-", "n/a", "provisionado", "a definir", "indefinido"):
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _qty_held_on_date_inclusive(tx_list: list[dict[str, Any]], target_date: date) -> float:
    ordered = sorted(tx_list, key=lambda t: (str(t.get("date") or ""), str(t.get("id") or "")))
    qty = 0.0
    for tx in ordered:
        tx_dt = _parse_iso_date(tx.get("date"))
        if tx_dt > target_date:
            break
        op = str(tx.get("operation") or "compra").lower()
        q = float(parse_pt_number(tx.get("quantity")) or 0.0)
        if op in ("compra", "aplicacao", "bonificacao"):
            qty += q
        elif op in ("venda", "resgate", "fracao"):
            qty = max(0.0, qty - q)
        elif op in ("desdobramento", "grupamento") and q > 0:
            qty *= q
    return qty


def _normalize_div_type(raw_type: str, asset_class: str) -> str:
    n = _norm_header(raw_type or "")
    if "jcp" in n or "jscp" in n or "juros" in n:
        return "jcp"
    if asset_class == "fii":
        return "rendimento"
    if "rend" in n and "tribut" in n:
        return "rendimento"
    if "restit" in n:
        return "restituicao"
    return "dividendo"


def read_cached_upcoming_dividends(
    root_dir: str | Path,
    tickers_by_class: dict[str, str],
) -> tuple[dict[str, list[dict[str, Any]]], bool]:
    """Read upcoming dividends strictly from cache (0 network calls) and report if any active ticker is stale."""
    eligible = {
        str(tk).strip().upper(): str(ac).strip().lower()
        for tk, ac in tickers_by_class.items()
        if is_safe_url_ticker(tk) and str(ac).strip().lower() in ("acao", "fii", "bdr", "etf")
    }
    if not eligible:
        return {}, False
    cache_path = Path(root_dir) / "data" / "upcoming_dividends_cache.json"
    cache: dict[str, Any] = load_tiered_dict_cache(root_dir, cache_path, "upcoming_dividends_cache", max_age_hours=24.0)
    now = time.time()
    ttl_sec = 6.0 * 3600.0
    out: dict[str, list[dict[str, Any]]] = {}
    is_stale = False
    for tk in eligible:
        ent = cache.get(tk)
        if isinstance(ent, dict) and isinstance(ent.get("events"), list):
            out[tk] = ent["events"]
            eff_ttl = 3600.0 if ent.get("negative") else ttl_sec
            if (now - float(ent.get("fetchedAt") or 0.0)) >= eff_ttl:
                is_stale = True
        else:
            out[tk] = []
            is_stale = True
    return out, is_stale


async def get_upcoming_dividends_catalog(
    root_dir: str | Path,
    tickers_by_class: dict[str, str],
    force_refresh: bool = False,
    as_of: date | None = None,
) -> dict[str, list[dict[str, Any]]]:
    eligible = {
        str(tk).strip().upper(): str(ac).strip().lower()
        for tk, ac in tickers_by_class.items()
        if is_safe_url_ticker(tk) and str(ac).strip().lower() in ("acao", "fii", "bdr", "etf")
    }
    if len(eligible) > 150:
        eligible = dict(sorted(eligible.items())[:150])
    if not eligible:
        return {}

    ref_date = as_of or today_brt()
    min_pay_keep = ref_date - timedelta(days=7)
    min_com_prov = ref_date - timedelta(days=120)

    cache_path = Path(root_dir) / "data" / "upcoming_dividends_cache.json"
    cache: dict[str, Any] = load_tiered_dict_cache(root_dir, cache_path, "upcoming_dividends_cache", max_age_hours=24.0)
    now = time.time()
    ttl_sec = 6.0 * 3600.0  # 6 hours

    to_fetch: list[tuple[str, str]] = []
    for tk, ac in sorted(eligible.items()):
        ent = cache.get(tk)
        eff_ttl = 3600.0 if (isinstance(ent, dict) and ent.get("negative")) else ttl_sec
        if (
            force_refresh
            or not isinstance(ent, dict)
            or not isinstance(ent.get("events"), list)
            or (now - float(ent.get("fetchedAt") or 0.0)) >= eff_ttl
        ):
            to_fetch.append((tk, ac))

    if to_fetch:
        sem = asyncio.Semaphore(6)
        i10_slug_map = {"acao": "acoes", "fii": "fiis", "etf": "etfs", "bdr": "bdrs"}
        si_slug_map = {"acao": "acao", "fii": "fii"}
        hdrs = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json,text/html",
        }

        async def _fetch_one(client: httpx.AsyncClient, tk: str, ac: str) -> tuple[str, list[dict[str, Any]] | None]:
            async with sem:
                if not is_safe_url_ticker(tk):
                    return tk, None
                safe_tk_lower = _url_quote(tk.lower(), safe="")
                # 1) Primary: Investidor10 HTML table
                slug = i10_slug_map.get(ac)
                if slug:
                    try:
                        resp = await client.get(
                            f"https://investidor10.com.br/{slug}/{safe_tk_lower}/",
                            headers=hdrs,
                            timeout=8.0,
                        )
                        if resp.status_code == 200:
                            soup = BeautifulSoup(resp.text, "lxml")
                            tbl = soup.select_one("#table-dividends-history")
                            if tbl:
                                evs: list[dict[str, Any]] = []
                                for tr in tbl.select("tbody tr"):
                                    cols = [td.get_text(strip=True) for td in tr.select("td")]
                                    if len(cols) < 4:
                                        continue
                                    com_dt = _parse_br_date_str(cols[1])
                                    pay_dt = _parse_br_date_str(cols[2])
                                    unit_v = parse_pt_number(cols[3])
                                    if unit_v is None or unit_v <= 0:
                                        continue
                                    keep = (pay_dt is not None and pay_dt >= min_pay_keep) or (
                                        pay_dt is None and com_dt is not None and com_dt >= min_com_prov
                                    )
                                    if not keep:
                                        continue
                                    evs.append(
                                        {
                                            "type": _normalize_div_type(cols[0], ac),
                                            "dataCom": com_dt.strftime("%Y-%m-%d") if com_dt else None,
                                            "payDate": pay_dt.strftime("%Y-%m-%d") if pay_dt else None,
                                            "unitValue": round(float(unit_v), 8),
                                            "source": "investidor10",
                                        }
                                    )
                                return tk, evs
                            # HTTP 200 without dividends table (e.g., ETF/BDR with no earnings): valid empty result
                            if not si_slug_map.get(ac):
                                return tk, []
                    except Exception:
                        pass

                # 2) Fallback: StatusInvest JSON API (acao/fii)
                si_slug = si_slug_map.get(ac)
                if si_slug:
                    try:
                        resp = await client.get(
                            f"https://statusinvest.com.br/{si_slug}/companytickerprovents",
                            params={"ticker": tk, "chartProventsType": 2},
                            headers=hdrs,
                            timeout=8.0,
                        )
                        if resp.status_code == 200:
                            data = resp.json()
                            evs = []
                            for m in (data.get("assetEarningsModels") or []):
                                com_dt = _parse_br_date_str(m.get("ed"))
                                pay_dt = _parse_br_date_str(m.get("pd"))
                                unit_v = parse_pt_number(m.get("v"))
                                if unit_v is None or unit_v <= 0:
                                    continue
                                keep = (pay_dt is not None and pay_dt >= min_pay_keep) or (
                                    pay_dt is None and com_dt is not None and com_dt >= min_com_prov
                                )
                                if not keep:
                                    continue
                                evs.append(
                                    {
                                        "type": _normalize_div_type(str(m.get("et") or ""), ac),
                                        "dataCom": com_dt.strftime("%Y-%m-%d") if com_dt else None,
                                        "payDate": pay_dt.strftime("%Y-%m-%d") if pay_dt else None,
                                        "unitValue": round(float(unit_v), 8),
                                        "source": "statusinvest",
                                    }
                                )
                            return tk, evs
                    except Exception:
                        pass
                return tk, None

        async with create_async_client(timeout=10.0) as client:
            fetched = await asyncio.gather(*[_fetch_one(client, tk, ac) for tk, ac in to_fetch])

        dirty = False
        for tk, evs in fetched:
            if evs is not None:
                cache[tk] = {"fetchedAt": now, "events": evs}
                dirty = True
            else:
                prev = cache.get(tk)
                prev_evs = prev.get("events") if (isinstance(prev, dict) and isinstance(prev.get("events"), list)) else []
                cache[tk] = {"fetchedAt": now, "events": prev_evs, "negative": True}
                dirty = True
        if dirty:
            write_tiered_cache(root_dir, cache_path, "upcoming_dividends_cache", cache)

    out: dict[str, list[dict[str, Any]]] = {}
    for tk in eligible:
        ent = cache.get(tk)
        if isinstance(ent, dict) and isinstance(ent.get("events"), list):
            out[tk] = ent["events"]
        else:
            out[tk] = []
    return out


def compute_upcoming_dividends(
    holdings: list[dict[str, Any]],
    transactions: list[dict[str, Any]],
    existing_dividends: list[dict[str, Any]],
    upcoming_catalog: dict[str, list[dict[str, Any]]],
    as_of: date | None = None,
) -> dict[str, Any]:
    ref_date = as_of or today_brt()
    min_com_prov = ref_date - timedelta(days=120)
    cut_30d = ref_date + timedelta(days=30)

    tx_by_tk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for tx in transactions:
        tk = str(tx.get("ticker") or "").strip().upper()
        if tk:
            tx_by_tk[tk].append(tx)

    # Track already recorded dividends on/before today to avoid showing paid ones as upcoming
    paid_keys: set[tuple[str, str]] = set()
    for d in existing_dividends:
        tk = str(d.get("ticker") or "").strip().upper()
        pd_s = str(d.get("payDate") or "")[:10]
        if tk and pd_s:
            paid_keys.add((tk, pd_s))

    items: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str, str, float]] = set()

    for h in holdings:
        ac = str(h.get("assetClass") or "").lower()
        if ac not in ("acao", "fii", "bdr", "etf"):
            continue
        cur_qty = float(h.get("quantity") or 0.0)
        if cur_qty <= 1e-12:
            continue
        tk = str(h.get("ticker") or "").strip().upper()
        raw_events = upcoming_catalog.get(tk) or []
        tlist = tx_by_tk.get(tk, [])

        for ev in raw_events:
            com_dt = _parse_br_date_str(ev.get("dataCom"))
            pay_dt = _parse_br_date_str(ev.get("payDate"))
            unit_v = float(parse_pt_number(ev.get("unitValue")) or 0.0)
            if unit_v <= 0:
                continue

            # Only truly upcoming / provisioned payouts
            if pay_dt is not None:
                if pay_dt < ref_date:
                    continue
                if pay_dt == ref_date and (tk, pay_dt.strftime("%Y-%m-%d")) in paid_keys:
                    continue
            else:
                if com_dt is None or com_dt < min_com_prov:
                    continue

            ev_type = str(ev.get("type") or ("rendimento" if ac == "fii" else "dividendo")).lower()
            com_s = com_dt.strftime("%Y-%m-%d") if com_dt else ""
            pay_s = pay_dt.strftime("%Y-%m-%d") if pay_dt else ""
            dedup_k = (tk, com_s, pay_s, ev_type, round(unit_v, 5))
            if dedup_k in seen_keys:
                continue
            seen_keys.add(dedup_k)

            # Eligibility & quantity
            if com_dt is not None and com_dt <= ref_date:
                elig_qty = _qty_held_on_date_inclusive(tlist, com_dt)
                if elig_qty <= 1e-12:
                    continue
                status = "garantido"
            else:
                elig_qty = cur_qty
                status = "a_vencer"

            ir_rate = JCP_IR_RATE if ev_type == "jcp" else 0.0
            gross_tot = round(elig_qty * unit_v, 2)
            net_unit = round(unit_v * (1.0 - ir_rate), 6)
            net_tot = round(elig_qty * unit_v * (1.0 - ir_rate), 2)

            items.append(
                {
                    "ticker": tk,
                    "name": str(h.get("name") or tk),
                    "assetClass": ac,
                    "type": ev_type,
                    "dataCom": com_s or None,
                    "payDate": pay_s or None,
                    "quantity": round(elig_qty, 6),
                    "unitValue": round(unit_v, 6),
                    "netUnitValue": net_unit,
                    "irRate": ir_rate,
                    "grossTotal": gross_tot,
                    "netTotal": net_tot,
                    "status": status,
                    "source": str(ev.get("source") or "investidor10"),
                }
            )

    items.sort(
        key=lambda x: (
            x["payDate"] is None,
            x["payDate"] or "9999-12-31",
            x["dataCom"] or "9999-12-31",
            x["ticker"],
        )
    )

    total_net = round(sum(float(x["netTotal"]) for x in items), 2)
    guaranteed_net = round(sum(float(x["netTotal"]) for x in items if x["status"] == "garantido"), 2)
    next_30d_net = round(
        sum(
            float(x["netTotal"])
            for x in items
            if x["payDate"] and _parse_iso_date(x["payDate"]) <= cut_30d
        ),
        2,
    )
    dated_items = [x for x in items if x["payDate"]]
    next_pay_date = dated_items[0]["payDate"] if dated_items else None
    next_pay_tickers = sorted({x["ticker"] for x in dated_items if x["payDate"] == next_pay_date}) if next_pay_date else []

    return {
        "items": items,
        "summary": {
            "count": len(items),
            "totalNet": total_net,
            "next30dNet": next_30d_net,
            "guaranteedNet": guaranteed_net,
            "nextPayDate": next_pay_date,
            "nextPayTickers": next_pay_tickers,
        },
    }


def _jcp_ir_rate_for_date(pay_dt: date) -> float:
    return JCP_IR_RATE if pay_dt >= date(2026, 1, 1) else 0.15


def _is_duplicate_dividend(
    candidate: dict[str, Any],
    existing_list: list[dict[str, Any]],
    used_ids: set[str],
) -> str | None:
    cand_tk = str(candidate.get("ticker") or "").strip().upper()
    cand_pd = _parse_br_date_str(candidate.get("payDate"))
    if not cand_tk or cand_pd is None:
        return None
    cand_net = float(parse_pt_number(candidate.get("netValue")) or 0.0)
    cand_unit = float(parse_pt_number(candidate.get("unitValue")) or 0.0)
    cand_type = str(candidate.get("type") or "").strip().lower()

    for ex in existing_list:
        ex_id = str(ex.get("id") or "")
        if ex_id and ex_id in used_ids:
            continue
        ex_tk = str(ex.get("ticker") or "").strip().upper()
        if ex_tk != cand_tk:
            continue
        ex_pd = _parse_br_date_str(ex.get("payDate"))
        if ex_pd is None or abs((ex_pd - cand_pd).days) > 4:
            continue
        ex_net = float(parse_pt_number(ex.get("netValue")) or 0.0)
        ex_unit = float(parse_pt_number(ex.get("unitValue")) or 0.0)
        ex_type = str(ex.get("type") or "").strip().lower()

        net_tol = max(0.05, 0.12 * max(ex_net, cand_net))
        unit_match = ex_unit > 0 and cand_unit > 0 and abs(ex_unit - cand_unit) <= max(0.005, 0.08 * max(ex_unit, cand_unit))
        net_match = ex_net > 0 and cand_net > 0 and abs(ex_net - cand_net) <= net_tol
        same_day_type = ex_pd == cand_pd and bool(ex_type) and ex_type == cand_type
        same_type_ok = (ex_pd == cand_pd) or (not ex_type or not cand_type or ex_type == cand_type)
        if same_day_type or (same_type_ok and (net_match or unit_match)):
            return ex_id or f"{ex_tk}|{ex_pd}|{ex_net}"
    return None


async def _fetch_paid_dividends_history_for_tickers(
    tickers_by_class: dict[str, str],
    as_of: date,
) -> dict[str, list[dict[str, Any]]]:
    eligible = {
        str(tk).strip().upper(): str(ac).strip().lower()
        for tk, ac in tickers_by_class.items()
        if is_safe_url_ticker(tk) and str(ac).strip().lower() in ("acao", "fii", "bdr", "etf")
    }
    if len(eligible) > 150:
        eligible = dict(sorted(eligible.items())[:150])
    if not eligible:
        return {}

    sem = asyncio.Semaphore(6)
    i10_slug_map = {"acao": "acoes", "fii": "fiis", "etf": "etfs", "bdr": "bdrs"}
    si_slug_map = {"acao": "acao", "fii": "fii"}
    hdrs = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json,text/html",
    }

    async def _fetch_one(client: httpx.AsyncClient, tk: str, ac: str) -> tuple[str, list[dict[str, Any]]]:
        async with sem:
            if not is_safe_url_ticker(tk):
                return tk, []
            safe_tk_lower = _url_quote(tk.lower(), safe="")
            # 1) Primary: Investidor10 HTML table (exact Data-Com + Data Pagto + Tipo + Valor)
            slug = i10_slug_map.get(ac)
            if slug:
                try:
                    resp = await client.get(
                        f"https://investidor10.com.br/{slug}/{safe_tk_lower}/",
                        headers=hdrs,
                        timeout=8.0,
                    )
                    if resp.status_code == 200:
                        soup = BeautifulSoup(resp.text, "lxml")
                        tbl = soup.select_one("#table-dividends-history")
                        if tbl:
                            evs: list[dict[str, Any]] = []
                            for tr in tbl.select("tbody tr"):
                                cols = [td.get_text(strip=True) for td in tr.select("td")]
                                if len(cols) < 4:
                                    continue
                                com_dt = _parse_br_date_str(cols[1])
                                pay_dt = _parse_br_date_str(cols[2])
                                unit_v = parse_pt_number(cols[3])
                                if com_dt is None or pay_dt is None or pay_dt > as_of or unit_v is None or unit_v <= 0:
                                    continue
                                evs.append(
                                    {
                                        "type": _normalize_div_type(cols[0], ac),
                                        "dataCom": com_dt.strftime("%Y-%m-%d"),
                                        "payDate": pay_dt.strftime("%Y-%m-%d"),
                                        "unitValue": round(float(unit_v), 8),
                                    }
                                )
                            return tk, evs
                except Exception:
                    pass

            # 2) Fallback: StatusInvest JSON API (acao/fii)
            si_slug = si_slug_map.get(ac)
            if si_slug:
                try:
                    resp = await client.get(
                        f"https://statusinvest.com.br/{si_slug}/companytickerprovents",
                        params={"ticker": tk, "chartProventsType": 2},
                        headers=hdrs,
                        timeout=8.0,
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        evs = []
                        for m in (data.get("assetEarningsModels") or []):
                            com_dt = _parse_br_date_str(m.get("ed"))
                            pay_dt = _parse_br_date_str(m.get("pd"))
                            unit_v = parse_pt_number(m.get("v"))
                            if com_dt is None or pay_dt is None or pay_dt > as_of or unit_v is None or unit_v <= 0:
                                continue
                            evs.append(
                                {
                                    "type": _normalize_div_type(str(m.get("et") or ""), ac),
                                    "dataCom": com_dt.strftime("%Y-%m-%d"),
                                    "payDate": pay_dt.strftime("%Y-%m-%d"),
                                    "unitValue": round(float(unit_v), 8),
                                }
                            )
                        return tk, evs
                except Exception:
                    pass
            return tk, []

    async with create_async_client(timeout=10.0) as client:
        fetched = await asyncio.gather(*[_fetch_one(client, tk, ac) for tk, ac in sorted(eligible.items())])
    return {tk: evs for tk, evs in fetched}


async def sync_portfolio_dividends_from_yahoo(
    root_dir: str | Path,
    vault_data: dict[str, Any],
    as_of: date | None = None,
) -> dict[str, Any]:
    ref_date = as_of or today_brt()
    txs = list(vault_data.get("transactions") or [])
    raw_existing = list(vault_data.get("dividends") or [])

    # Purge legacy broken Yahoo entries (used Data-Ex, ignored JCP IR, duplicated B3 & future payouts)
    existing_divs = [d for d in raw_existing if str(d.get("source") or "") != "yahoo_sync"]
    removed_legacy = len(raw_existing) - len(existing_divs)
    existing_hashes = {str(d.get("importHash") or "") for d in existing_divs if d.get("importHash")}
    used_ids: set[str] = set()

    by_tk: dict[str, list[dict[str, Any]]] = {}
    class_by_tk: dict[str, str] = {}
    for tx in txs:
        ac = str(tx.get("assetClass") or "acao").lower()
        if ac not in ("acao", "fii", "bdr", "etf"):
            continue
        tk = str(tx.get("ticker") or "").strip().upper()
        if not tk:
            continue
        by_tk.setdefault(tk, []).append(tx)
        class_by_tk[tk] = ac

    if not by_tk:
        vault_data["dividends"] = sorted(existing_divs, key=lambda d: str(d.get("payDate") or ""), reverse=True)
        return {"addedCount": 0, "skippedDuplicates": 0, "removedLegacy": removed_legacy, "tickersChecked": 0}

    fetched_map = await _fetch_paid_dividends_history_for_tickers(class_by_tk, as_of=ref_date)

    added = 0
    skipped = 0
    for tk, events in fetched_map.items():
        ac = class_by_tk[tk]
        tx_list = by_tk[tk]
        for ev in events:
            com_dt = _parse_br_date_str(ev.get("dataCom"))
            pay_dt = _parse_br_date_str(ev.get("payDate"))
            unit_v = float(parse_pt_number(ev.get("unitValue")) or 0.0)
            if com_dt is None or pay_dt is None or pay_dt > ref_date or unit_v <= 0:
                continue
            held_qty = _qty_held_on_date_inclusive(tx_list, com_dt)
            if held_qty <= 1e-6:
                continue
            ev_type = str(ev.get("type") or ("rendimento" if ac == "fii" else "dividendo")).lower()
            ir_rate = _jcp_ir_rate_for_date(pay_dt) if ev_type == "jcp" else 0.0
            net_val = round(held_qty * unit_v * (1.0 - ir_rate), 2)
            if net_val <= 0:
                continue

            pay_iso = pay_dt.strftime("%Y-%m-%d")
            com_iso = com_dt.strftime("%Y-%m-%d")
            raw_key = f"div_sync|{pay_iso}|{com_iso}|{tk}|{ev_type}|{round(unit_v, 5)}"
            h = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
            if h in existing_hashes:
                skipped += 1
                continue

            candidate = {
                "payDate": pay_iso,
                "ticker": tk,
                "assetClass": ac,
                "type": ev_type,
                "quantity": round(held_qty, 6),
                "unitValue": round(unit_v, 6),
                "netValue": net_val,
            }
            matched_id = _is_duplicate_dividend(candidate, existing_divs, used_ids)
            if matched_id is not None:
                used_ids.add(matched_id)
                skipped += 1
                continue

            new_id = str(uuid.uuid4())
            existing_hashes.add(h)
            used_ids.add(new_id)
            existing_divs.append(
                {
                    "id": new_id,
                    **candidate,
                    "dataCom": com_iso,
                    "source": "div_sync",
                    "importHash": h,
                }
            )
            added += 1

    vault_data["dividends"] = sorted(existing_divs, key=lambda d: str(d.get("payDate") or ""), reverse=True)
    return {
        "addedCount": added,
        "skippedDuplicates": skipped,
        "removedLegacy": removed_legacy,
        "tickersChecked": len(by_tk),
    }


def _build_monthly_dividends_all(dividends: list[dict[str, Any]], as_of: date | None = None) -> list[dict[str, Any]]:
    ref_date = as_of or today_brt()
    cur_ym = ref_date.strftime("%Y-%m")
    valid_months = sorted({str(d.get("payDate") or "")[:7] for d in dividends if len(str(d.get("payDate") or "")) >= 7})
    earliest_ym = valid_months[0] if valid_months else cur_ym
    months = _month_range_from_start(earliest_ym, ref_date, min_months=12, max_months=60)
    buckets = {
        m: {"month": m, "label": f"{m[5:7]}/{m[2:4]}", "acao": 0.0, "fii": 0.0, "bdr": 0.0, "etf": 0.0, "outros": 0.0, "total": 0.0}
        for m in months
    }
    for d in dividends:
        m = str(d.get("payDate") or "")[:7]
        if m not in buckets:
            continue
        val = float(parse_pt_number(d.get("netValue")) or 0.0)
        ac = str(d.get("assetClass") or "outros").lower()
        k = ac if ac in ("acao", "fii", "bdr", "etf") else "outros"
        buckets[m][k] = round(buckets[m][k] + val, 2)
        buckets[m]["total"] = round(buckets[m]["total"] + val, 2)
    return [buckets[m] for m in months]


def _month_end_date(ym: str) -> date:
    y = int(ym[:4])
    m = int(ym[5:7])
    if m == 12:
        return date(y, 12, 31)
    return date(y, m + 1, 1) - timedelta(days=1)


def _month_range_from_start(start_ym: str, end_dt: date, min_months: int = 12, max_months: int = 60) -> list[str]:
    ey, em = end_dt.year, end_dt.month
    try:
        sy, sm = int(start_ym[:4]), int(start_ym[5:7])
    except Exception:
        sy, sm = ey, em
    total = (ey - sy) * 12 + (em - sm) + 1
    total = max(min_months, min(max_months, total))
    y, m = ey, em
    labels: list[str] = []
    for _ in range(total):
        labels.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    labels.reverse()
    return labels


def _downsample_spark(vals: list[float], max_points: int) -> list[float]:
    if len(vals) <= max_points:
        return [round(v, 2) for v in vals]
    step = (len(vals) - 1) / (max_points - 1)
    out = [vals[round(i * step)] for i in range(max_points)]
    return [round(v, 2) for v in out]


def compute_portfolio_twr_series(
    transactions: list[dict[str, Any]],
    dividends: list[dict[str, Any]],
    price_history: dict[str, dict[str, float]] | None,
    current_prices: dict[str, float],
    as_of: date | None = None,
) -> dict[str, Any]:
    if not transactions:
        return {"twrTotalPct": 0.0, "twr12mPct": 0.0, "sparkTotal": [0.0, 0.0], "spark12m": [0.0, 0.0]}

    ref_date = as_of or today_brt()
    today_str = ref_date.strftime("%Y-%m-%d")
    hist = price_history or {}

    tx_by_tk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    earliest_dt: date | None = None
    for t in sorted(transactions, key=lambda x: (str(x.get("date") or ""), str(x.get("id") or ""))):
        tk = str(t.get("ticker") or "").strip().upper()
        if tk:
            tx_by_tk[tk].append(t)
        ds = str(t.get("date") or "")[:10]
        if ds:
            dt_o = _parse_iso_date(ds)
            if earliest_dt is None or dt_o < earliest_dt:
                earliest_dt = dt_o

    anchors: dict[str, tuple[date, float, date, float]] = {}
    for tk, tlist in tx_by_tk.items():
        first_buy = next(
            (t for t in tlist if str(t.get("operation") or "").lower() in ("compra", "aplicacao") and float(parse_pt_number(t.get("unitPrice")) or 0.0) > 0),
            None,
        )
        if not first_buy:
            continue
        f_dt = _parse_iso_date(first_buy.get("date"))
        f_p = float(parse_pt_number(first_buy.get("unitPrice")) or 0.0)
        if tk in current_prices and current_prices[tk] > 0:
            anchors[tk] = (f_dt, f_p, ref_date, float(current_prices[tk]))
        else:
            last_sale = next(
                (t for t in reversed(tlist) if float(parse_pt_number(t.get("unitPrice")) or 0.0) > 0),
                None,
            )
            if last_sale:
                anchors[tk] = (f_dt, f_p, _parse_iso_date(last_sale.get("date")), float(parse_pt_number(last_sale.get("unitPrice")) or 0.0))

    events: dict[str, dict[str, Any]] = defaultdict(lambda: {"txs": [], "div": 0.0})
    for t in sorted(transactions, key=lambda x: (str(x.get("date") or ""), str(x.get("id") or ""))):
        dt_s = str(t.get("date") or "")[:10]
        if dt_s:
            events[dt_s]["txs"].append(t)
    for d in dividends:
        dt_s = str(d.get("payDate") or "")[:10]
        val = float(parse_pt_number(d.get("netValue")) or 0.0)
        if dt_s and val > 0:
            events[dt_s]["div"] += val

    # Ensure monthly sampling checkpoints so sparklines are smooth
    if earliest_dt is not None:
        start_ym = earliest_dt.strftime("%Y-%m")
        for ym in _month_range_from_start(start_ym, ref_date, min_months=12, max_months=60):
            me = _month_end_date(ym)
            if earliest_dt <= me <= ref_date:
                events[me.strftime("%Y-%m-%d")]
    events[today_str]

    qtys: dict[str, float] = defaultdict(float)
    last_p: dict[str, float] = {}
    quota_price = 1.0
    quotas = 0.0
    curve: list[tuple[str, float]] = []

    for dt_s in sorted(events.keys()):
        if dt_s > today_str:
            break
        ev = events[dt_s]
        dt_obj = _parse_iso_date(dt_s)

        traded_p: dict[str, float] = {}
        for t in ev["txs"]:
            tk = str(t.get("ticker") or "").strip().upper()
            op = str(t.get("operation") or "").lower()
            up = float(parse_pt_number(t.get("unitPrice")) or 0.0)
            if tk and op in ("compra", "venda", "aplicacao", "resgate") and up > 0:
                traded_p[tk] = up
                last_p[tk] = up

        eq = 0.0
        for tk, q in qtys.items():
            if q <= 1e-12:
                continue
            if dt_s == today_str and tk in current_prices and current_prices[tk] > 0:
                p = float(current_prices[tk])
            elif tk in traded_p:
                p = traded_p[tk]
            elif hist.get(tk):
                p = _lookup_price_on_date(hist[tk], dt_s, last_p.get(tk, 0.0))
            elif tk in anchors:
                f_dt, f_p, e_dt, e_p = anchors[tk]
                p = _interpolate_log_price(f_dt, f_p, e_dt, e_p, dt_obj)
            else:
                p = last_p.get(tk, 0.0)
            if p > 0:
                last_p[tk] = p
                eq += q * p

        div_val = float(ev["div"])
        if quotas > 1e-12 and eq > 0:
            quota_price = (eq + div_val) / quotas
            if div_val > 0 and quota_price > 0:
                quotas = max(0.0, eq / quota_price)

        for t in ev["txs"]:
            tk = str(t.get("ticker") or "").strip().upper()
            if not tk:
                continue
            op = str(t.get("operation") or "compra").lower()
            q = float(parse_pt_number(t.get("quantity")) or 0.0)
            up = float(parse_pt_number(t.get("unitPrice")) or 0.0)
            fees = float(parse_pt_number(t.get("fees")) or 0.0)
            if op in ("compra", "aplicacao"):
                cf = q * (up if up > 0 else last_p.get(tk, 0.0)) + fees
                if quota_price > 0 and cf > 0:
                    quotas += cf / quota_price
                qtys[tk] += q
            elif op in ("venda", "resgate"):
                sell_q = min(qtys[tk], q)
                cf = sell_q * (up if up > 0 else last_p.get(tk, 0.0)) - fees
                qtys[tk] -= sell_q
                if sum(v for v in qtys.values() if v > 1e-12) <= 1e-12:
                    quotas = 0.0
                elif quota_price > 0 and cf > 0:
                    quotas = max(0.0, quotas - cf / quota_price)
            elif op == "bonificacao":
                qtys[tk] += q
                if up > 0 and quota_price > 0:
                    quotas += (q * up) / quota_price
            elif op == "fracao":
                qtys[tk] = max(0.0, qtys[tk] - q)
            elif op in ("desdobramento", "grupamento") and q > 0:
                qtys[tk] *= q

        if quotas > 1e-12 or curve:
            curve.append((dt_s, quota_price))

    if not curve or math.isnan(quota_price) or math.isinf(quota_price):
        return {"twrTotalPct": 0.0, "twr12mPct": 0.0, "sparkTotal": [0.0, 0.0], "spark12m": [0.0, 0.0]}

    last_q = curve[-1][1]
    twr_total = round((last_q - 1.0) * 100.0, 2)

    cut_12m_str = (ref_date - timedelta(days=365)).strftime("%Y-%m-%d")
    base_12m_q = curve[0][1]
    for dt_s, qp in curve:
        if dt_s <= cut_12m_str:
            base_12m_q = qp
        else:
            break
    twr_12m = round(((last_q / base_12m_q) - 1.0) * 100.0, 2) if base_12m_q > 0 else twr_total

    total_vals = [(qp - 1.0) * 100.0 for _, qp in curve]
    vals_12m = [((qp / base_12m_q) - 1.0) * 100.0 for dt_s, qp in curve if dt_s >= cut_12m_str and base_12m_q > 0]
    if len(vals_12m) < 2:
        vals_12m = [0.0, twr_12m]
    if len(total_vals) < 2:
        total_vals = [0.0, twr_total]

    return {
        "twrTotalPct": twr_total,
        "twr12mPct": twr_12m,
        "sparkTotal": _downsample_spark(total_vals, 24),
        "spark12m": _downsample_spark(vals_12m, 16),
    }


def compute_twr_monthly_breakdown(
    transactions: list[dict[str, Any]],
    dividends: list[dict[str, Any]],
    price_history: dict[str, dict[str, float]] | None,
    current_prices: dict[str, float],
    as_of: date | None = None,
) -> dict[str, Any]:
    empty = {
        "baseMonth": "",
        "baseLabel": "",
        "monthly": [],
        "annual": [],
        "summary": {
            "totalPct": 0.0,
            "twr12mPct": 0.0,
            "lastMonthPct": 0.0,
            "lastMonthLabel": "",
            "startMonth": "",
            "endMonth": "",
        },
    }
    if not transactions:
        return empty

    ref_date = as_of or today_brt()
    today_str = ref_date.strftime("%Y-%m-%d")
    hist = price_history or {}

    ordered_txs = sorted(transactions, key=lambda x: (str(x.get("date") or ""), str(x.get("id") or "")))
    tx_by_tk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    earliest_dt: date | None = None
    for t in ordered_txs:
        tk = str(t.get("ticker") or "").strip().upper()
        if tk:
            tx_by_tk[tk].append(t)
        ds = str(t.get("date") or "")[:10]
        if ds:
            dt_o = _parse_iso_date(ds)
            if earliest_dt is None or dt_o < earliest_dt:
                earliest_dt = dt_o

    if earliest_dt is None:
        return empty

    anchors: dict[str, tuple[date, float, date, float]] = {}
    for tk, tlist in tx_by_tk.items():
        first_buy = next(
            (t for t in tlist if str(t.get("operation") or "").lower() in ("compra", "aplicacao") and float(parse_pt_number(t.get("unitPrice")) or 0.0) > 0),
            None,
        )
        if not first_buy:
            continue
        f_dt = _parse_iso_date(first_buy.get("date"))
        f_p = float(parse_pt_number(first_buy.get("unitPrice")) or 0.0)
        if tk in current_prices and current_prices[tk] > 0:
            anchors[tk] = (f_dt, f_p, ref_date, float(current_prices[tk]))
        else:
            last_sale = next(
                (t for t in reversed(tlist) if float(parse_pt_number(t.get("unitPrice")) or 0.0) > 0),
                None,
            )
            if last_sale:
                anchors[tk] = (f_dt, f_p, _parse_iso_date(last_sale.get("date")), float(parse_pt_number(last_sale.get("unitPrice")) or 0.0))

    events: dict[str, dict[str, Any]] = defaultdict(lambda: {"txs": [], "div": 0.0})
    for t in ordered_txs:
        dt_s = str(t.get("date") or "")[:10]
        if dt_s:
            events[dt_s]["txs"].append(t)
    for d in dividends:
        dt_s = str(d.get("payDate") or "")[:10]
        val = float(parse_pt_number(d.get("netValue")) or 0.0)
        if dt_s and val > 0:
            events[dt_s]["div"] += val

    months = _calendar_months_between(earliest_dt.strftime("%Y-%m"), ref_date.strftime("%Y-%m"))
    for ym in months:
        me = _month_end_date(ym)
        if earliest_dt <= me <= ref_date:
            events[me.strftime("%Y-%m-%d")]
    events[today_str]

    qtys: dict[str, float] = defaultdict(float)
    last_p: dict[str, float] = {}
    quota_price = 1.0
    quotas = 0.0
    month_end_quota: dict[str, float] = {}
    curve: list[tuple[str, float]] = []

    for dt_s in sorted(events.keys()):
        if dt_s > today_str:
            break
        ev = events[dt_s]
        dt_obj = _parse_iso_date(dt_s)

        traded_p: dict[str, float] = {}
        for t in ev["txs"]:
            tk = str(t.get("ticker") or "").strip().upper()
            op = str(t.get("operation") or "").lower()
            up = float(parse_pt_number(t.get("unitPrice")) or 0.0)
            if tk and op in ("compra", "venda", "aplicacao", "resgate") and up > 0:
                traded_p[tk] = up
                last_p[tk] = up

        eq = 0.0
        for tk, q in qtys.items():
            if q <= 1e-12:
                continue
            if dt_s == today_str and tk in current_prices and current_prices[tk] > 0:
                p = float(current_prices[tk])
            elif tk in traded_p:
                p = traded_p[tk]
            elif hist.get(tk):
                p = _lookup_price_on_date(hist[tk], dt_s, last_p.get(tk, 0.0))
            elif tk in anchors:
                f_dt, f_p, e_dt, e_p = anchors[tk]
                p = _interpolate_log_price(f_dt, f_p, e_dt, e_p, dt_obj)
            else:
                p = last_p.get(tk, 0.0)
            if p > 0:
                last_p[tk] = p
                eq += q * p

        div_val = float(ev["div"])
        if quotas > 1e-12 and eq > 0:
            quota_price = (eq + div_val) / quotas
            if div_val > 0 and quota_price > 0:
                quotas = max(0.0, eq / quota_price)

        for t in ev["txs"]:
            tk = str(t.get("ticker") or "").strip().upper()
            if not tk:
                continue
            op = str(t.get("operation") or "compra").lower()
            q = float(parse_pt_number(t.get("quantity")) or 0.0)
            up = float(parse_pt_number(t.get("unitPrice")) or 0.0)
            fees = float(parse_pt_number(t.get("fees")) or 0.0)
            if op in ("compra", "aplicacao"):
                cf = q * (up if up > 0 else last_p.get(tk, 0.0)) + fees
                if quota_price > 0 and cf > 0:
                    quotas += cf / quota_price
                qtys[tk] += q
            elif op in ("venda", "resgate"):
                sell_q = min(qtys[tk], q)
                cf = sell_q * (up if up > 0 else last_p.get(tk, 0.0)) - fees
                qtys[tk] -= sell_q
                if sum(v for v in qtys.values() if v > 1e-12) <= 1e-12:
                    quotas = 0.0
                elif quota_price > 0 and cf > 0:
                    quotas = max(0.0, quotas - cf / quota_price)
            elif op == "bonificacao":
                qtys[tk] += q
                if up > 0 and quota_price > 0:
                    quotas += (q * up) / quota_price
            elif op == "fracao":
                qtys[tk] = max(0.0, qtys[tk] - q)
            elif op in ("desdobramento", "grupamento") and q > 0:
                qtys[tk] *= q

        if quotas > 1e-12 or curve:
            curve.append((dt_s, quota_price))
        month_end_quota[dt_s[:7]] = quota_price

    if not months or math.isnan(quota_price) or math.isinf(quota_price):
        return empty

    monthly: list[dict[str, Any]] = []
    prev_q = 1.0
    for ym in months:
        q = float(month_end_quota.get(ym, prev_q))
        m_ret = round(((q / prev_q) - 1.0) * 100.0, 2) if prev_q > 0 else 0.0
        cum_ret = round((q - 1.0) * 100.0, 2)
        monthly.append(
            {
                "month": ym,
                "label": f"{ym[5:7]}/{ym[2:4]}",
                "returnPct": m_ret,
                "cumPct": cum_ret,
                "quota": round(q, 8),
            }
        )
        prev_q = q

    # Group annual rows using exact high-precision quota ratios (zero rounding drift)
    years_order = sorted({int(m["month"][:4]) for m in monthly})
    by_year_months: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for m in monthly:
        by_year_months[int(m["month"][:4])].append(m)

    annual_asc: list[dict[str, Any]] = []
    year_start_q = 1.0
    for yr in years_order:
        ym_list = by_year_months[yr]
        m_dict: dict[str, float | None] = {f"{mm:02d}": None for mm in range(1, 13)}
        for item in ym_list:
            m_dict[item["month"][5:7]] = item["returnPct"]
        end_q = float(month_end_quota.get(ym_list[-1]["month"], year_start_q))
        annual_pct = round(((end_q / year_start_q) - 1.0) * 100.0, 2) if year_start_q > 0 else 0.0
        acc_pct = round((end_q - 1.0) * 100.0, 2)
        annual_asc.append(
            {
                "year": yr,
                "months": m_dict,
                "annualPct": annual_pct,
                "accumulatedPct": acc_pct,
            }
        )
        year_start_q = end_q

    last_q = curve[-1][1] if curve else prev_q
    total_pct = round((last_q - 1.0) * 100.0, 2)
    cut_12m_str = (ref_date - timedelta(days=365)).strftime("%Y-%m-%d")
    base_12m_q = curve[0][1] if curve else 1.0
    for dt_s, qp in curve:
        if dt_s <= cut_12m_str:
            base_12m_q = qp
        else:
            break
    twr_12m = round(((last_q / base_12m_q) - 1.0) * 100.0, 2) if base_12m_q > 0 else total_pct

    base_ym = _prev_month_ym(months[0])
    return {
        "baseMonth": base_ym,
        "baseLabel": f"{base_ym[5:7]}/{base_ym[2:4]}",
        "monthly": monthly,
        "annual": list(reversed(annual_asc)),
        "summary": {
            "totalPct": total_pct,
            "twr12mPct": twr_12m,
            "lastMonthPct": monthly[-1]["returnPct"],
            "lastMonthLabel": monthly[-1]["label"],
            "startMonth": months[0],
            "endMonth": months[-1],
        },
    }


def _build_evolution_by_group(
    transactions: list[dict[str, Any]],
    holdings: list[dict[str, Any]],
    price_history: dict[str, dict[str, float]] | None,
    as_of: date | None = None,
) -> dict[str, list[dict[str, Any]]]:
    ref_date = as_of or today_brt()
    cur_ym = ref_date.strftime("%Y-%m")
    hist = price_history or {}

    if not transactions:
        months = _month_range_from_start(cur_ym, ref_date, min_months=12, max_months=12)
        empty = [
            {"month": ym, "label": f"{ym[5:7]}/{ym[2:4]}", "invested": 0.0, "equity": 0.0, "capitalGain": 0.0}
            for ym in months
        ]
        return {"all": empty}

    ordered_txs = sorted(transactions, key=lambda t: (str(t.get("date") or ""), str(t.get("id") or "")))
    earliest_ym = str(ordered_txs[0].get("date") or cur_ym)[:7]
    months = _month_range_from_start(earliest_ym, ref_date, min_months=12, max_months=60)

    # Map tickers to group keys, current values, and anchors for smooth RF/Tesouro interpolation
    tk_group: dict[str, str] = {}
    cur_hold_by_tk: dict[str, dict[str, Any]] = {}
    for h in holdings:
        gk = _get_holding_group_key(h["assetClass"], h["ticker"], h.get("name", ""), h.get("marketSource", ""))
        tk_group[h["ticker"]] = gk
        cur_hold_by_tk[h["ticker"]] = h
    for t in ordered_txs:
        tk = str(t.get("ticker") or "").strip().upper()
        if tk and tk not in tk_group:
            tk_group[tk] = _get_holding_group_key(str(t.get("assetClass") or "acao"), tk, str(t.get("name") or ""))

    tx_by_tk: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in ordered_txs:
        tk = str(t.get("ticker") or "").strip().upper()
        if tk:
            tx_by_tk[tk].append(t)

    anchors: dict[str, tuple[date, float, date, float]] = {}
    for tk, tlist in tx_by_tk.items():
        first_buy = next(
            (t for t in tlist if str(t.get("operation") or "").lower() in ("compra", "aplicacao") and float(parse_pt_number(t.get("unitPrice")) or 0.0) > 0),
            None,
        )
        if not first_buy:
            continue
        f_dt = _parse_iso_date(first_buy.get("date"))
        f_p = float(parse_pt_number(first_buy.get("unitPrice")) or 0.0)
        if tk in cur_hold_by_tk and float(cur_hold_by_tk[tk].get("currentPrice") or 0.0) > 0:
            anchors[tk] = (f_dt, f_p, ref_date, float(cur_hold_by_tk[tk]["currentPrice"]))

    present_groups = sorted(set(tk_group.values()))
    result: dict[str, list[dict[str, Any]]] = {"all": []}
    for gk in present_groups:
        result[gk] = []

    qtys: dict[str, float] = defaultdict(float)
    costs: dict[str, float] = defaultdict(float)
    last_p: dict[str, float] = {}
    tx_idx = 0
    n_tx = len(ordered_txs)

    for m_idx, ym in enumerate(months):
        is_last = m_idx == len(months) - 1
        me_dt = ref_date if is_last else _month_end_date(ym)
        me_str = me_dt.strftime("%Y-%m-%d")

        while tx_idx < n_tx and str(ordered_txs[tx_idx].get("date") or "")[:7] <= ym:
            tx = ordered_txs[tx_idx]
            tx_idx += 1
            tk = str(tx.get("ticker") or "").strip().upper()
            if not tk:
                continue
            op = str(tx.get("operation") or "compra").lower()
            q = float(parse_pt_number(tx.get("quantity")) or 0.0)
            p = float(parse_pt_number(tx.get("unitPrice")) or 0.0)
            f = float(parse_pt_number(tx.get("fees")) or 0.0)
            if p > 0:
                last_p[tk] = p
            if op in ("compra", "aplicacao"):
                qtys[tk] += q
                costs[tk] += q * p + f
            elif op in ("venda", "resgate"):
                if qtys[tk] > 1e-12:
                    avg_p = costs[tk] / qtys[tk]
                    sell_q = min(qtys[tk], q)
                    costs[tk] = max(0.0, costs[tk] - sell_q * avg_p)
                    qtys[tk] = max(0.0, qtys[tk] - sell_q)
                    if qtys[tk] <= 1e-12:
                        qtys[tk] = 0.0
                        costs[tk] = 0.0
            elif op == "bonificacao":
                qtys[tk] += q
                costs[tk] += q * p
            elif op == "fracao":
                qtys[tk] = max(0.0, qtys[tk] - q)
                if qtys[tk] <= 1e-12:
                    qtys[tk] = 0.0
                    costs[tk] = 0.0
            elif op in ("desdobramento", "grupamento") and q > 0 and qtys[tk] > 0:
                qtys[tk] *= q

        inv_by_g: dict[str, float] = defaultdict(float)
        eq_by_g: dict[str, float] = defaultdict(float)

        if is_last:
            # Pin final bar exactly to live holdings so it matches KPI cards 100%
            for h in holdings:
                gk = tk_group.get(h["ticker"], "acao")
                inv_by_g[gk] += float(h.get("invested") or 0.0)
                eq_by_g[gk] += float(h.get("currentValue") or 0.0)
        else:
            for tk, q in qtys.items():
                if q <= 1e-12:
                    continue
                gk = tk_group.get(tk, "acao")
                inv_by_g[gk] += max(0.0, costs[tk])
                if hist.get(tk):
                    p = _lookup_price_on_date(hist[tk], me_str, last_p.get(tk, 0.0))
                elif tk in anchors:
                    f_dt, f_p, e_dt, e_p = anchors[tk]
                    p = _interpolate_log_price(f_dt, f_p, e_dt, e_p, me_dt)
                else:
                    p = last_p.get(tk, 0.0)
                if p > 0:
                    last_p[tk] = p
                    eq_by_g[gk] += q * p
                else:
                    eq_by_g[gk] += max(0.0, costs[tk])

        label = f"{ym[5:7]}/{ym[2:4]}"
        tot_inv = round(sum(inv_by_g.values()), 2)
        tot_eq = round(sum(eq_by_g.values()), 2)
        result["all"].append(
            {
                "month": ym,
                "label": label,
                "invested": tot_inv,
                "equity": tot_eq,
                "capitalGain": round(tot_eq - tot_inv, 2),
            }
        )
        for gk in present_groups:
            g_inv = round(inv_by_g.get(gk, 0.0), 2)
            g_eq = round(eq_by_g.get(gk, 0.0), 2)
            result[gk].append(
                {
                    "month": ym,
                    "label": label,
                    "invested": g_inv,
                    "equity": g_eq,
                    "capitalGain": round(g_eq - g_inv, 2),
                }
            )

    return result


def _generate_portfolio_insights(
    holdings: list[dict[str, Any]],
    alloc_sector: list[dict[str, Any]],
    kpis: dict[str, Any],
) -> list[dict[str, str]]:
    if not holdings:
        return [
            {
                "level": "info",
                "title": "Carteira vazia",
                "text": "Adicione seu primeiro aporte em '+ Novo Lançamento' ou importe sua planilha oficial da B3 (.xlsx/.csv) para ver gráficos, proventos e insights.",
            }
        ]

    insights: list[dict[str, str]] = []
    # Top winner & loser
    var_holdings = [h for h in holdings if h["assetClass"] != "renda_fixa"]
    if var_holdings:
        best = max(var_holdings, key=lambda h: h["capitalGainPct"])
        worst = min(var_holdings, key=lambda h: h["capitalGainPct"])
        if best["capitalGainPct"] > 0:
            insights.append(
                {
                    "level": "ok",
                    "title": f"Maior alta: {best['ticker']}",
                    "text": f"Valorização de +{format_pt_num(best['capitalGainPct'])}% (lucro de R$ {format_pt_num(best['capitalGain'])}).",
                }
            )
        if worst["capitalGainPct"] < -5:
            insights.append(
                {
                    "level": "warn",
                    "title": f"Maior queda: {worst['ticker']}",
                    "text": f"Queda de {format_pt_num(worst['capitalGainPct'])}% frente ao PM — verifique se os fundamentos seguem sólidos.",
                }
            )

    # Concentration alerts
    top_asset = max(holdings, key=lambda h: h["weightPct"])
    if top_asset["weightPct"] > 25 and len(holdings) >= 3:
        insights.append(
            {
                "level": "warn",
                "title": f"Concentração em {top_asset['ticker']}",
                "text": f"Este ativo representa {format_pt_num(top_asset['weightPct'])}% do patrimônio total.",
            }
        )
    if alloc_sector and alloc_sector[0]["pct"] > 35 and len(alloc_sector) >= 2:
        insights.append(
            {
                "level": "warn",
                "title": f"Concentração setorial: {alloc_sector[0]['label']}",
                "text": f"O setor soma {format_pt_num(alloc_sector[0]['pct'])}% da carteira. Considere diversificar nos próximos aportes.",
            }
        )

    # Cross-check valuation upside on B3 stocks
    discounted = [
        h
        for h in holdings
        if h.get("valuation") and (h["valuation"].get("consensusCount") or 0) >= 3
    ]
    if discounted:
        names = ", ".join(h["ticker"] for h in discounted[:3])
        insights.append(
            {
                "level": "ok",
                "title": "Ações com desconto na carteira",
                "text": f"{names} apresentam convergência positiva em pelo menos 3 dos 4 métodos de valuation.",
            }
        )

    if kpis.get("yocPct", 0) >= 8:
        insights.append(
            {
                "level": "ok",
                "title": "Excelente Yield on Cost",
                "text": f"Sua carteira já rende {format_pt_num(kpis['yocPct'])}% a.a. sobre o custo aplicado (últimos 12M).",
            }
        )

    return insights[:5]


async def compute_portfolio_dashboard(
    root_dir: str | Path,
    vault_data: dict[str, Any],
    vault_status: dict[str, Any],
    refresh_quotes: bool = False,
    saved_projections: dict[str, dict[str, Any]] | None = None,
    include_live_upcoming: bool = False,
) -> dict[str, Any]:
    txs = list(vault_data.get("transactions") or [])
    divs = list(vault_data.get("dividends") or [])
    targets = vault_data.get("targets") or {"byClass": {}}

    active_info = get_active_portfolio_tickers(txs)
    active_tickers = set(active_info.get("tickers") or [])

    var_tickers = list(
        {
            str(tx.get("ticker") or "").strip().upper()
            for tx in txs
            if str(tx.get("assetClass") or "").lower() != "renda_fixa" and tx.get("ticker")
        }
    )
    active_var_tickers = [tk for tk in var_tickers if tk in active_tickers] if active_tickers else var_tickers
    crypto_tickers = {
        str(tx.get("ticker") or "").strip().upper()
        for tx in txs
        if str(tx.get("assetClass") or "").lower() == "cripto" and tx.get("ticker")
    }
    fii_tickers = sorted(
        {
            str(tx.get("ticker") or "").strip().upper()
            for tx in txs
            if str(tx.get("assetClass") or "").lower() == "fii" and tx.get("ticker")
        }
    )
    active_fii_tickers = [tk for tk in fii_tickers if tk in active_tickers] if active_tickers else fii_tickers

    tesouro_bond_aliases: dict[str, set[str]] = {}
    earliest_tesouro_dt: date | None = None
    for tx in txs:
        if str(tx.get("assetClass") or "").lower() != "renda_fixa":
            continue
        tk = str(tx.get("ticker") or "").strip().upper()
        nm = str(tx.get("name") or "").strip()
        if not tk or "TESOURO" not in f"{tk} {nm}".upper():
            continue
        aliases = tesouro_bond_aliases.setdefault(tk, set())
        aliases.add(_normalize_tesouro_key(tk))
        if nm:
            aliases.add(_normalize_tesouro_key(nm))
        d_s = str(tx.get("date") or "")[:10]
        if d_s:
            d_obj = _parse_iso_date(d_s)
            if earliest_tesouro_dt is None or d_obj < earliest_tesouro_dt:
                earliest_tesouro_dt = d_obj
    has_tesouro = bool(tesouro_bond_aliases)

    earliest_dt: date | None = None
    for tx in txs:
        d_s = str(tx.get("date") or "")[:10]
        if d_s:
            d_obj = _parse_iso_date(d_s)
            if earliest_dt is None or d_obj < earliest_dt:
                earliest_dt = d_obj

    div_tickers_by_class = {
        str(tx.get("ticker") or "").strip().upper(): str(tx.get("assetClass") or "acao").lower()
        for tx in txs
        if str(tx.get("assetClass") or "").lower() in ("acao", "fii", "bdr", "etf") and tx.get("ticker")
    }
    active_div_tickers_by_class = (
        {tk: ac for tk, ac in div_tickers_by_class.items() if tk in active_tickers}
        if active_tickers
        else div_tickers_by_class
    )

    upcoming_stale = False
    if include_live_upcoming or refresh_quotes:
        upcoming_coro = (
            get_upcoming_dividends_catalog(root_dir, active_div_tickers_by_class, force_refresh=refresh_quotes)
            if active_div_tickers_by_class
            else asyncio.sleep(0, result={})
        )
        upcoming_res_is_tuple = False
    else:
        upcoming_coro = asyncio.sleep(
            0,
            result=read_cached_upcoming_dividends(root_dir, active_div_tickers_by_class)
            if active_div_tickers_by_class
            else ({}, False),
        )
        upcoming_res_is_tuple = True

    macro_rates, quotes_map, tesouro_catalog, tesouro_history, price_history, fii_meta, upcoming_raw, benchmarks_history = await asyncio.gather(
        get_bcb_macro_rates(root_dir),
        fetch_live_quotes_for_tickers(root_dir, active_var_tickers, force_refresh=refresh_quotes, crypto_tickers=crypto_tickers) if active_var_tickers else asyncio.sleep(0, result={}),
        get_tesouro_direto_catalog(root_dir, force_refresh=refresh_quotes) if has_tesouro else asyncio.sleep(0, result={}),
        get_tesouro_direto_history(root_dir, tesouro_bond_aliases, earliest_date=earliest_tesouro_dt, force_refresh=refresh_quotes) if has_tesouro else asyncio.sleep(0, result={}),
        get_portfolio_price_history(root_dir, var_tickers, earliest_date=earliest_dt, force_refresh=refresh_quotes, crypto_tickers=crypto_tickers) if var_tickers else asyncio.sleep(0, result={}),
        get_fii_classification_map(root_dir, active_fii_tickers, force_refresh=refresh_quotes) if active_fii_tickers else asyncio.sleep(0, result={}),
        upcoming_coro,
        get_benchmarks_history(root_dir, earliest_date=earliest_dt, force_refresh=refresh_quotes),
    )
    if upcoming_res_is_tuple and isinstance(upcoming_raw, tuple):
        upcoming_cat, upcoming_stale = upcoming_raw
    else:
        upcoming_cat = upcoming_raw if isinstance(upcoming_raw, dict) else {}

    if tesouro_history:
        price_history = dict(price_history)
        for tk, series in tesouro_history.items():
            if series:
                price_history[tk] = series

    stocks_cache = _load_shared_stocks_cache(root_dir, max_age_hours=1.0, allow_stale_fallback=True)
    stocks_by_tk = {s["ticker"]: s for s in (stocks_cache.get("stocks") or [])}
    proj_map = saved_projections if isinstance(saved_projections, dict) else {}

    holdings = compute_holdings_from_ledger(
        txs,
        divs,
        quotes_map,
        macro_rates,
        stocks_by_tk,
        tesouro_catalog=tesouro_catalog,
        price_history=price_history,
        saved_projections=proj_map,
        fii_meta=fii_meta,
    )

    # Group-level TWR (Sistema de Cotas)
    cur_prices_map = {h["ticker"]: float(h["currentPrice"]) for h in holdings}
    tx_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    tk_group_map: dict[str, str] = {}
    for h in holdings:
        tk_group_map[h["ticker"]] = _get_holding_group_key(h["assetClass"], h["ticker"], h.get("name", ""), h.get("marketSource", ""))
    for tx in txs:
        tk = str(tx.get("ticker") or "").strip().upper()
        gk = tk_group_map.get(tk) or _get_holding_group_key(str(tx.get("assetClass") or "acao"), tk, str(tx.get("name") or ""))
        tx_groups[gk].append(tx)
        tk_group_map.setdefault(tk, gk)
    div_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in divs:
        tk = str(d.get("ticker") or "").strip().upper()
        gk = tk_group_map.get(tk) or _get_holding_group_key(str(d.get("assetClass") or "acao"), tk)
        div_groups[gk].append(d)
    group_twr: dict[str, float] = {
        gk: compute_group_twr(g_txs, div_groups.get(gk, []), price_history, cur_prices_map)
        for gk, g_txs in tx_groups.items()
    }

    total_value = round(sum(h["currentValue"] for h in holdings), 2)
    total_invested = round(sum(h["invested"] for h in holdings), 2)
    capital_gain = round(total_value - total_invested, 2)
    capital_gain_pct = round((capital_gain / total_invested) * 100.0, 2) if total_invested > 0 else 0.0
    total_div = round(sum(float(parse_pt_number(d.get("netValue")) or 0.0) for d in divs), 2)
    cut_12m = today_brt() - timedelta(days=365)
    div_12m = round(
        sum(
            float(parse_pt_number(d.get("netValue")) or 0.0)
            for d in divs
            if _parse_iso_date(d.get("payDate")) >= cut_12m
        ),
        2,
    )
    total_realized = round(sum(h["realizedGain"] for h in holdings), 2)
    total_profit = round(capital_gain + total_div + total_realized, 2)
    total_profit_pct = round((total_profit / total_invested) * 100.0, 2) if total_invested > 0 else 0.0
    yoc_pct = round((div_12m / total_invested) * 100.0, 2) if total_invested > 0 else 0.0
    proj_annual_div = round(sum(h["projectedAnnualDividend"] for h in holdings), 2)
    proj_monthly_div = round(proj_annual_div / 12.0, 2)

    twr_series = compute_portfolio_twr_series(txs, divs, price_history, cur_prices_map)

    kpis = {
        "totalValue": total_value,
        "totalInvested": total_invested,
        "capitalGain": capital_gain,
        "capitalGainPct": capital_gain_pct,
        "dividendsTotal": total_div,
        "dividends12m": div_12m,
        "realizedGain": total_realized,
        "totalProfit": total_profit,
        "totalProfitPct": total_profit_pct,
        "yocPct": yoc_pct,
        "projectedAnnualDividend": proj_annual_div,
        "projectedMonthlyDividend": proj_monthly_div,
        "assetsCount": len(holdings),
        "twr12mPct": twr_series["twr12mPct"],
        "twrTotalPct": twr_series["twrTotalPct"],
        "twrSpark12m": twr_series["spark12m"],
        "twrSparkTotal": twr_series["sparkTotal"],
    }

    # Allocation by Asset Class (kept for backward compat)
    by_class: dict[str, float] = {}
    for h in holdings:
        ac = h["assetClass"]
        by_class[ac] = by_class.get(ac, 0.0) + h["currentValue"]
    alloc_class = [
        {
            "key": k,
            "label": ASSET_CLASS_LABELS.get(k, k),
            "value": round(v, 2),
            "pct": round((v / total_value) * 100.0, 2) if total_value > 0 else 0.0,
            "color": ASSET_CLASS_COLORS.get(k, "#94a3b8"),
        }
        for k, v in sorted(by_class.items(), key=lambda kv: kv[1], reverse=True)
    ]

    # Allocation by Group (separates Tesouro Direto vs Renda Fixa with distinct colors)
    by_group: dict[str, float] = {}
    assets_by_group_raw: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for h in holdings:
        gk = tk_group_map.get(h["ticker"]) or _get_holding_group_key(h["assetClass"], h["ticker"], h.get("name", ""), h.get("marketSource", ""))
        val = float(h["currentValue"])
        by_group[gk] = by_group.get(gk, 0.0) + val
        assets_by_group_raw[gk].append(h)

    alloc_group = [
        {
            "key": gk,
            "label": GROUP_LABELS.get(gk, gk),
            "value": round(v, 2),
            "pct": round((v / total_value) * 100.0, 2) if total_value > 0 else 0.0,
            "color": GROUP_COLORS.get(gk, "#94a3b8"),
        }
        for gk, v in sorted(by_group.items(), key=lambda kv: kv[1], reverse=True)
    ]

    alloc_assets_by_group: dict[str, list[dict[str, Any]]] = {}
    for gk, items in assets_by_group_raw.items():
        g_tot = sum(float(x["currentValue"]) for x in items) or 1.0
        sorted_items = sorted(items, key=lambda x: float(x["currentValue"]), reverse=True)
        alloc_assets_by_group[gk] = [
            {
                "ticker": x["ticker"],
                "label": x["ticker"],
                "name": x.get("name") or x["ticker"],
                "value": round(float(x["currentValue"]), 2),
                "pct": round((float(x["currentValue"]) / g_tot) * 100.0, 2),
                "color": _SECTOR_PALETTE[idx % len(_SECTOR_PALETTE)],
            }
            for idx, x in enumerate(sorted_items)
        ]

    # Allocation of Stocks by Segment
    stocks_only = [h for h in holdings if h["assetClass"] == "acao"]
    stocks_tot = sum(float(h["currentValue"]) for h in stocks_only)
    st_by_seg: dict[str, float] = {}
    for h in stocks_only:
        seg = str(h.get("sector") or "Outros")
        st_by_seg[seg] = st_by_seg.get(seg, 0.0) + float(h["currentValue"])
    alloc_stocks_by_seg = [
        {
            "label": k,
            "value": round(v, 2),
            "pct": round((v / stocks_tot) * 100.0, 2) if stocks_tot > 0 else 0.0,
            "color": _SECTOR_PALETTE[idx % len(_SECTOR_PALETTE)],
        }
        for idx, (k, v) in enumerate(sorted(st_by_seg.items(), key=lambda kv: kv[1], reverse=True))
    ]

    # Allocation of FIIs by Type (Papel / Tijolo / FoF / Híbrido) and by Segment
    fiis_only = [h for h in holdings if h["assetClass"] == "fii"]
    fiis_tot = sum(float(h["currentValue"]) for h in fiis_only)
    fii_by_type: dict[str, float] = {}
    fii_by_seg: dict[str, float] = {}
    for h in fiis_only:
        ft = str(h.get("fiiType") or "Outros")
        fs = str(h.get("fiiSegment") or h.get("sector") or "Outros")
        fii_by_type[ft] = fii_by_type.get(ft, 0.0) + float(h["currentValue"])
        fii_by_seg[fs] = fii_by_seg.get(fs, 0.0) + float(h["currentValue"])
    alloc_fiis_by_type = [
        {
            "label": k,
            "value": round(v, 2),
            "pct": round((v / fiis_tot) * 100.0, 2) if fiis_tot > 0 else 0.0,
            "color": FII_TYPE_COLORS.get(k, _SECTOR_PALETTE[idx % len(_SECTOR_PALETTE)]),
        }
        for idx, (k, v) in enumerate(sorted(fii_by_type.items(), key=lambda kv: kv[1], reverse=True))
    ]
    alloc_fiis_by_seg = [
        {
            "label": k,
            "value": round(v, 2),
            "pct": round((v / fiis_tot) * 100.0, 2) if fiis_tot > 0 else 0.0,
            "color": _SECTOR_PALETTE[idx % len(_SECTOR_PALETTE)],
        }
        for idx, (k, v) in enumerate(sorted(fii_by_seg.items(), key=lambda kv: kv[1], reverse=True))
    ]

    # Allocation by Sector / Segment (kept for backward compat / insights)
    by_sector: dict[str, float] = {}
    for h in holdings:
        sec = h["sector"] or "Outros"
        by_sector[sec] = by_sector.get(sec, 0.0) + h["currentValue"]
    alloc_sector = [
        {
            "label": k,
            "value": round(v, 2),
            "pct": round((v / total_value) * 100.0, 2) if total_value > 0 else 0.0,
            "color": _SECTOR_PALETTE[idx % len(_SECTOR_PALETTE)],
        }
        for idx, (k, v) in enumerate(sorted(by_sector.items(), key=lambda kv: kv[1], reverse=True))
    ]

    evo_by_group = _build_evolution_by_group(txs, holdings, price_history)
    monthly_divs_all = _build_monthly_dividends_all(divs)
    upcoming_divs = compute_upcoming_dividends(holdings, txs, divs, upcoming_cat)
    profitability_by_group: dict[str, dict[str, Any]] = {
        "all": compute_twr_monthly_breakdown(txs, divs, price_history, cur_prices_map),
    }
    for gk, g_txs in tx_groups.items():
        profitability_by_group[gk] = compute_twr_monthly_breakdown(
            g_txs, div_groups.get(gk, []), price_history, cur_prices_map
        )

    return {
        "kpis": kpis,
        "macro": macro_rates,
        "holdings": holdings,
        "groupTwr": group_twr,
        "profitability": {
            "benchmarks": benchmarks_history,
            "byGroup": profitability_by_group,
        },
        "allocationByClass": alloc_class,
        "allocationByGroup": alloc_group,
        "allocationAssetsByGroup": alloc_assets_by_group,
        "allocationStocksBySegment": alloc_stocks_by_seg,
        "allocationFiisByType": alloc_fiis_by_type,
        "allocationFiisBySegment": alloc_fiis_by_seg,
        "allocationBySector": alloc_sector,
        "monthlyDividends": monthly_divs_all,
        "monthlyDividends12m": monthly_divs_all[-12:],
        "upcomingDividends": upcoming_divs["items"],
        "upcomingDividendsSummary": upcoming_divs["summary"],
        "upcomingDividendsStale": bool(upcoming_stale),
        "evolutionByGroup": evo_by_group,
        "evolution12m": evo_by_group["all"][-12:],
        "insights": _generate_portfolio_insights(holdings, alloc_sector, kpis),
        "transactions": sorted(txs, key=lambda t: str(t.get("date") or ""), reverse=True),
        "dividends": sorted(divs, key=lambda d: str(d.get("payDate") or ""), reverse=True),
        "targets": targets,
        "b3Imports": vault_data.get("b3Imports") or [],
        "vaultStatus": vault_status,
    }


def compute_rebalancing(
    dashboard: dict[str, Any],
    contribution_amount: float = 0.0,
    targets_by_class: dict[str, float] | None = None,
) -> dict[str, Any]:
    contrib = max(0.0, float(contribution_amount or 0.0))
    targets = targets_by_class or (dashboard.get("targets") or {}).get("byClass") or {}
    cur_total = float((dashboard.get("kpis") or {}).get("totalValue") or 0.0)
    future_total = cur_total + contrib
    holdings = dashboard.get("holdings") or []

    cur_by_class: dict[str, float] = {}
    for h in holdings:
        ac = h["assetClass"]
        cur_by_class[ac] = cur_by_class.get(ac, 0.0) + float(h["currentValue"])

    all_keys = ["acao", "fii", "renda_fixa", "etf", "bdr", "cripto"]
    target_sum = sum(max(0.0, float(targets.get(k) or 0.0)) for k in all_keys)

    # Calculate deficits relative to future total
    raw_rows: list[dict[str, Any]] = []
    deficits: dict[str, float] = {}
    for k in all_keys:
        t_pct = max(0.0, float(targets.get(k) or 0.0))
        norm_t = (t_pct / target_sum) * 100.0 if target_sum > 0 else 0.0
        cur_val = cur_by_class.get(k, 0.0)
        cur_pct = (cur_val / cur_total) * 100.0 if cur_total > 0 else 0.0
        target_val = future_total * (norm_t / 100.0)
        deficit = max(0.0, target_val - cur_val)
        deficits[k] = deficit
        raw_rows.append(
            {
                "assetClass": k,
                "label": ASSET_CLASS_LABELS[k],
                "currentValue": round(cur_val, 2),
                "currentPct": round(cur_pct, 2),
                "targetPct": round(t_pct, 2),
                "gapPct": round(norm_t - cur_pct, 2),
                "suggestedAmount": 0.0,
                "suggestedTickers": [],
            }
        )

    total_deficit = sum(deficits.values())
    for row in raw_rows:
        k = row["assetClass"]
        if contrib > 0 and total_deficit > 0:
            row["suggestedAmount"] = round(contrib * (deficits[k] / total_deficit), 2)
        elif contrib > 0 and target_sum > 0:
            row["suggestedAmount"] = round(contrib * (row["targetPct"] / target_sum), 2)

        # Suggest assets inside the class (prioritizing B3 valuation score/consensus when available)
        class_assets = [h for h in holdings if h["assetClass"] == k]
        class_assets.sort(
            key=lambda h: (
                -((h.get("valuation") or {}).get("aiScore") or 0),
                h["weightPct"],
            )
        )
        row["suggestedTickers"] = [h["ticker"] for h in class_assets[:3]]

    return {
        "contribution": round(contrib, 2),
        "targetSum": round(target_sum, 2),
        "currentTotal": round(cur_total, 2),
        "projectedTotal": round(future_total, 2),
        "rows": raw_rows,
    }


def build_portfolio_ai_prompt(dashboard: dict[str, Any]) -> str:
    kpis = dashboard.get("kpis") or {}
    macro = dashboard.get("macro") or {}
    holdings = dashboard.get("holdings") or []
    alloc_cls = dashboard.get("allocationByClass") or []
    alloc_sec = dashboard.get("allocationBySector") or []

    cls_line = " | ".join(f"{a['label']}: {format_pt_num(a['pct'])}%" for a in alloc_cls) or "—"
    sec_line = " | ".join(f"{a['label']}: {format_pt_num(a['pct'])}%" for a in alloc_sec[:8]) or "—"

    rows = [
        "| Ticker | Tipo | Setor | Peso | Lucro/Prej. | YoC 12M | DY | Consenso Val. |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for h in holdings[:20]:
        val = h.get("valuation") or {}
        val_txt = f"{val['consensusCount']}/4 (Score {val['aiScore']})" if val else "—"
        rows.append(
            f"| {h['ticker']} | {h['assetClassLabel']} | {h['sector']} | "
            f"{format_pt_num(h['weightPct'])}% | {format_pt_num(h['capitalGainPct'])}% | "
            f"{format_pt_num(h['yocPct'])}% | {format_pt_num(h.get('dy'))}% | {val_txt} |"
        )

    return "\n".join(
        [
            "Você é um planejador financeiro CFP / analista CNPI sênior especializado no mercado brasileiro (B3, FIIs, ETFs, BDRs e Renda Fixa).",
            "",
            f"Analise minha carteira consolidada (**Selic {format_pt_num(macro.get('selic'))}% | CDI {format_pt_num(macro.get('cdi'))}% | IPCA 12M {format_pt_num(macro.get('ipca12m'))}%**):",
            f"- **Patrimônio Total:** R$ {format_pt_num(kpis.get('totalValue'))} | **Valor Aplicado:** R$ {format_pt_num(kpis.get('totalInvested'))}",
            f"- **Rentabilidade Total (c/ proventos):** {format_pt_num(kpis.get('totalProfitPct'))}% (R$ {format_pt_num(kpis.get('totalProfit'))})",
            f"- **Proventos 12M:** R$ {format_pt_num(kpis.get('dividends12m'))} (**YoC:** {format_pt_num(kpis.get('yocPct'))}%) | **Renda Passiva Projetada:** R$ {format_pt_num(kpis.get('projectedMonthlyDividend'))}/mês",
            f"- **Distribuição por Classe:** {cls_line}",
            f"- **Principais Setores:** {sec_line}",
            "",
            "### Posições na Carteira",
            *rows,
            "",
            "Responda em português objetivo:",
            "1. **Diagnóstico de Diversificação e Risco** (concentração por ativo, setor e sensibilidade à Selic atual);",
            "2. **Sustentabilidade da Renda Passiva e Pontos de Atenção**;",
            "3. **Estratégia Prática para os Próximos Aportes** (quais classes/setores reforçar e se algum ativo merece cautela).",
        ]
    )


def get_active_portfolio_tickers(transactions: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Calcula rapidamente (em memória, sem rede) os tickers com posição ativa no cofre."""
    qtys: dict[tuple[str, str], float] = defaultdict(float)
    ordered = sorted(transactions or [], key=lambda t: (str(t.get("date") or ""), str(t.get("id") or "")))
    for tx in ordered:
        ac = str(tx.get("assetClass") or "acao").strip().lower()
        tk = str(tx.get("ticker") or "").strip().upper()
        if not tk:
            continue
        op = str(tx.get("operation") or "compra").strip().lower()
        q = float(parse_pt_number(tx.get("quantity")) or 0.0)
        key = (ac, tk)
        if op in ("compra", "aplicacao", "bonificacao"):
            qtys[key] += q
        elif op in ("venda", "resgate", "fracao"):
            qtys[key] = max(0.0, qtys[key] - q)
        elif op in ("desdobramento", "grupamento") and q > 0 and qtys[key] > 0:
            qtys[key] *= q

    all_active = sorted({tk for (_ac, tk), qty in qtys.items() if qty > 1e-12})
    stock_active = sorted({tk for (ac, tk), qty in qtys.items() if ac == "acao" and qty > 1e-12})
    return {"tickers": all_active, "stockTickers": stock_active}


def export_portfolio_csv(holdings: list[dict[str, Any]]) -> bytes:
    def _fmt(v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, float):
            s = f"{v:.10f}".rstrip("0").rstrip(".") or "0"
            return s.replace(".", ",")
        return str(v).replace(".", ",")

    def _safe_txt(v: Any) -> str:
        s = str(v or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
        if s and s[0] in ("=", "+", "-", "@", "|"):
            s = "'" + s
        return s

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        [
            "Ticker", "Nome", "Classe", "Setor", "Quantidade", "Preco_Medio", "Cotacao_Atual",
            "Valor_Aplicado", "Saldo_Atual", "Variacao_RS", "Variacao_Pct", "Rentabilidade_TWR_Pct",
            "Proventos_Total", "Proventos_12M", "YoC_Pct", "Peso_Pct",
        ]
    )
    for h in holdings:
        writer.writerow(
            [
                _safe_txt(h.get("ticker")),
                _safe_txt(h.get("name")),
                _safe_txt(h.get("assetClassLabel")),
                _safe_txt(h.get("sector")),
                _fmt(h.get("quantity")),
                _fmt(h.get("avgPrice")),
                _fmt(h.get("currentPrice")),
                _fmt(h.get("invested")),
                _fmt(h.get("currentValue")),
                _fmt(h.get("capitalGain")),
                _fmt(h.get("capitalGainPct")),
                _fmt(h.get("twrPct")),
                _fmt(h.get("dividendsTotal")),
                _fmt(h.get("dividends12m")),
                _fmt(h.get("yocPct")),
                _fmt(h.get("weightPct")),
            ]
        )
    return buf.getvalue().encode("utf-8-sig")
