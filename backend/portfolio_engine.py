from __future__ import annotations

import asyncio
import hashlib
import math
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup

from backend.b3_importer import KNOWN_ETFS, _norm_header
from backend.market_data import BRT, create_async_client, get_bcb_selic
from backend.storage import ensure_directory, read_json_file, write_json_file
from backend.valuation import (
    compute_default_stock_valuations,
    format_pt_num,
    get_quant_ai_assessment,
    parse_pt_number,
)

ASSET_CLASS_LABELS = {
    "acao": "Ações",
    "fii": "FIIs",
    "etf": "ETFs",
    "bdr": "BDRs",
    "renda_fixa": "Renda Fixa",
    "cripto": "Cripto / Outros",
}

ASSET_CLASS_COLORS = {
    "acao": "#38bdf8",
    "fii": "#10b981",
    "etf": "#a78bfa",
    "bdr": "#f59e0b",
    "renda_fixa": "#60a5fa",
    "cripto": "#f472b6",
}

FIXED_INCOME_TEMPLATES = [
    {"ticker": "TESOURO SELIC", "name": "Tesouro Selic (Pós-fixado)", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "SELIC", "rate": 0.05},
    {"ticker": "TESOURO IPCA+", "name": "Tesouro IPCA+ (Inflação)", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "IPCA", "rate": 6.5},
    {"ticker": "TESOURO PREFIXADO", "name": "Tesouro Prefixado", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "PREFIXADO", "rate": 13.5},
    {"ticker": "CDB 100% CDI", "name": "CDB Pós-fixado 100% CDI", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "CDI", "rate": 100.0},
    {"ticker": "LCI 90% CDI", "name": "LCI Isenta IR 90% CDI", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "CDI", "rate": 90.0, "isTaxExempt": True},
    {"ticker": "LCA 90% CDI", "name": "LCA Isenta IR 90% CDI", "assetClass": "renda_fixa", "sector": "Renda Fixa", "indexer": "CDI", "rate": 90.0, "isTaxExempt": True},
]

_SECTOR_PALETTE = [
    "#38bdf8", "#a78bfa", "#10b981", "#f59e0b", "#60a5fa", "#fb7185",
    "#2dd4bf", "#facc15", "#818cf8", "#34d399", "#fb923c", "#94a3b8",
]


def _parse_iso_date(val: Any) -> date:
    s = str(val or "").strip()[:10]
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return date.today()


def _months_back_labels(count: int = 12) -> list[str]:
    today = date.today()
    y, m = today.year, today.month
    labels: list[str] = []
    for _ in range(count):
        labels.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    labels.reverse()
    return labels


async def get_bcb_macro_rates() -> dict[str, Any]:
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
        except Exception:
            pass

    cdi = round(max(0.0, selic - 0.10), 2)
    return {
        "selic": round(selic, 2),
        "cdi": cdi,
        "ipca12m": ipca_12m,
        "updatedAt": datetime.now().strftime("%d/%m/%Y"),
    }


async def get_fii_catalog(root_dir: str | Path, force_refresh: bool = False) -> dict[str, dict[str, Any]]:
    cache_path = Path(root_dir) / "data" / "fii_cache.json"
    if not force_refresh and cache_path.exists():
        age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
        if age_hours < 12.0:
            cached = read_json_file(cache_path)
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
            write_json_file(cache_path, catalog)
    except Exception:
        if cache_path.exists():
            fallback = read_json_file(cache_path)
            if isinstance(fallback, dict):
                return fallback
    return catalog


async def get_brapi_multi_catalog(root_dir: str | Path, force_refresh: bool = False) -> dict[str, dict[str, Any]]:
    cache_path = Path(root_dir) / "data" / "portfolio_quotes_cache.json"
    if not force_refresh and cache_path.exists():
        age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
        if age_hours < 12.0:
            cached = read_json_file(cache_path)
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
            write_json_file(cache_path, catalog)
    except Exception:
        if cache_path.exists():
            fallback = read_json_file(cache_path)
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
    if not force_refresh and cache_path.exists():
        age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
        if age_hours < 6.0:
            cached = read_json_file(cache_path)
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
                    key = _normalize_tesouro_key(f"{tipo} {yr_str}")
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
                        # Aliases for Renda+ (yr - 19) and Educa+ (yr - 4)
                        if yr_str.isdigit():
                            yr_num = int(yr_str)
                            tipo_norm = _norm_header(tipo)
                            if "renda+" in tipo_norm and "aposentadoria" in tipo_norm:
                                alias_k = _normalize_tesouro_key(f"{tipo} {yr_num - 19}")
                                catalog.setdefault(alias_k, entry)
                            elif "educa+" in tipo_norm:
                                alias_k = _normalize_tesouro_key(f"{tipo} {yr_num - 4}")
                                catalog.setdefault(alias_k, entry)
                    if line_count >= 650:
                        break
        if catalog:
            write_json_file(cache_path, catalog)
    except Exception:
        if cache_path.exists():
            fallback = read_json_file(cache_path)
            if isinstance(fallback, dict):
                return fallback
    return catalog


async def search_assets(root_dir: str | Path, query: str, limit: int = 15) -> list[dict[str, Any]]:
    q = str(query or "").strip().upper()
    if not q:
        return []

    stocks_cache = read_json_file(Path(root_dir) / "data" / "stocks_cache.json") or {}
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

    matches.sort(key=lambda pair: (pair[0], len(pair[1]["ticker"]), pair[1]["ticker"]))
    return [pair[1] for pair in matches[:limit]]


async def _fetch_yahoo_quote_quick(client: httpx.AsyncClient, tk: str) -> dict[str, Any] | None:
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}.SA?interval=1d&range=5d"
        resp = await client.get(url, timeout=8.0)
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
) -> dict[str, dict[str, Any]]:
    stocks_cache = read_json_file(Path(root_dir) / "data" / "stocks_cache.json") or {}
    stocks_by_tk = {s["ticker"]: s for s in (stocks_cache.get("stocks") or [])}
    fii_cat, brapi_cat = await asyncio.gather(
        get_fii_catalog(root_dir, force_refresh=force_refresh),
        get_brapi_multi_catalog(root_dir, force_refresh=force_refresh),
    )

    quotes: dict[str, dict[str, Any]] = {}
    need_yahoo: list[str] = []

    for raw_tk in set(t.strip().upper() for t in tickers if t and t.strip()):
        st = stocks_by_tk.get(raw_tk)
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
            if force_refresh:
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
            if force_refresh or quotes[raw_tk]["price"] <= 0:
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
            if force_refresh:
                need_yahoo.append(raw_tk)
        else:
            need_yahoo.append(raw_tk)

    if need_yahoo:
        async with create_async_client(timeout=8.0) as client:
            res_list = await asyncio.gather(*[_fetch_yahoo_quote_quick(client, tk) for tk in need_yahoo])
        for y in res_list:
            if not y:
                continue
            tk = y["ticker"]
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
    ref_date = as_of or date.today()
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
        rate = float(parse_pt_number(tx.get("rate")) if parse_pt_number(tx.get("rate")) is not None else 100.0)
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
                rem = qty * unit_p
                while rem > 0.001 and lots:
                    lot = lots[0]
                    if lot["principal"] <= rem:
                        rem -= lot["principal"]
                        lots.pop(0)
                    else:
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


def compute_holdings_from_ledger(
    transactions: list[dict[str, Any]],
    dividends: list[dict[str, Any]],
    quotes_map: dict[str, dict[str, Any]],
    macro_rates: dict[str, Any],
    stocks_by_ticker: dict[str, dict[str, Any]] | None = None,
    as_of: date | None = None,
    tesouro_catalog: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    stocks_map = stocks_by_ticker or {}
    td_map = tesouro_catalog or {}
    ref_date = as_of or date.today()
    cut_12m = ref_date - timedelta(days=365)

    # Group dividends by ticker
    div_total_by_tk: dict[str, float] = {}
    div_12m_by_tk: dict[str, float] = {}
    for d in dividends:
        tk = str(d.get("ticker") or "").strip().upper()
        val = float(parse_pt_number(d.get("netValue")) or 0.0)
        if not tk or val <= 0:
            continue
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
                    if qty < 1e-8:
                        qty = 0.0
                        cost = 0.0
            elif op == "bonificacao":
                qty += tx_q
                cost += tx_q * tx_p
            elif op == "fracao":
                qty = max(0.0, qty - tx_q)
                if qty < 1e-8:
                    qty = 0.0
                    cost = 0.0
            elif op in ("desdobramento", "grupamento"):
                # quantity stores ratio/factor (e.g. 2.0 for 2:1 split, 0.1 for 10:1 reverse split)
                if tx_q > 0 and qty > 0:
                    qty *= tx_q

        if qty <= 1e-6:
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
        proj_div = (current_val * (dy_val / 100.0)) if (dy_val is not None and dy_val > 0) else div_12m

        default_sector = (
            "ETFs" if ac == "etf" else ("BDRs / Internacional" if ac == "bdr" else ("FIIs" if ac == "fii" else ("Cripto" if ac == "cripto" else "Outros")))
        )
        sector = custom_sector or str(q_info.get("sector") or default_sector)
        name = str(q_info.get("name") or custom_name or tk)

        val_info = None
        if ac == "acao" and tk in stocks_map:
            st = stocks_map[tk]
            dv = compute_default_stock_valuations(st)
            qa = get_quant_ai_assessment(st, selic=float(macro_rates.get("selic") or 13.75), valuations=dv)
            val_info = {
                "bazinPrice": dv.get("bazinPrice"),
                "grahamPrice": dv.get("grahamPrice"),
                "dcfPrice": dv.get("dcfPrice"),
                "lynchRatio": dv.get("lynchRatio"),
                "aiScore": qa["score"],
                "consensusCount": qa["consensusCount"],
            }

        holdings.append(
            {
                "ticker": tk,
                "name": name,
                "assetClass": ac,
                "assetClassLabel": ASSET_CLASS_LABELS.get(ac, ac),
                "sector": sector,
                "logo": q_info.get("logo") or "",
                "quantity": round(qty, 6),
                "avgPrice": round(avg_price, 2),
                "currentPrice": round(cur_price, 2),
                "invested": round(cost, 2),
                "currentValue": round(current_val, 2),
                "capitalGain": round(cap_gain, 2),
                "capitalGainPct": round(cap_gain_pct, 2),
                "realizedGain": round(realized, 2),
                "dividendsTotal": round(div_tot, 2),
                "dividends12m": round(div_12m, 2),
                "totalReturn": round(total_ret, 2),
                "totalReturnPct": round(total_ret_pct, 2),
                "yocPct": round(yoc_pct, 2),
                "dy": round(dy_val, 2) if dy_val is not None else None,
                "projectedAnnualDividend": round(proj_div, 2),
                "weightPct": 0.0,
                "valuation": val_info,
            }
        )

    total_val = sum(h["currentValue"] for h in holdings)
    if total_val > 0:
        for h in holdings:
            h["weightPct"] = round((h["currentValue"] / total_val) * 100.0, 2)

    holdings.sort(key=lambda h: h["currentValue"], reverse=True)
    return holdings


def _qty_held_on_date(tx_list: list[dict[str, Any]], target_date: date) -> float:
    ordered = sorted(tx_list, key=lambda t: (str(t.get("date") or ""), str(t.get("id") or "")))
    qty = 0.0
    for tx in ordered:
        tx_dt = _parse_iso_date(tx.get("date"))
        if tx_dt >= target_date:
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


async def sync_portfolio_dividends_from_yahoo(root_dir: str | Path, vault_data: dict[str, Any]) -> dict[str, Any]:
    txs = list(vault_data.get("transactions") or [])
    existing_divs = list(vault_data.get("dividends") or [])
    existing_hashes = {str(d.get("importHash") or "") for d in existing_divs if d.get("importHash")}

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
        return {"addedCount": 0, "skippedDuplicates": 0, "tickersChecked": 0}

    async def _fetch_divs(client: httpx.AsyncClient, tk: str) -> tuple[str, dict[str, Any]]:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}.SA?interval=1mo&range=6y&events=div"
            resp = await client.get(url, timeout=10.0)
            resp.raise_for_status()
            res = resp.json()["chart"]["result"][0]
            return tk, (res.get("events") or {}).get("dividends") or {}
        except Exception:
            return tk, {}

    async with create_async_client(timeout=10.0) as client:
        fetched = await asyncio.gather(*[_fetch_divs(client, tk) for tk in by_tk.keys()])

    added = 0
    skipped = 0
    for tk, divs_dict in fetched:
        ac = class_by_tk[tk]
        tx_list = by_tk[tk]
        for ev in divs_dict.values():
            try:
                amt = float(ev["amount"])
                ts = int(ev["date"])
            except (KeyError, TypeError, ValueError):
                continue
            if amt <= 0:
                continue
            ex_dt = datetime.fromtimestamp(ts, tz=timezone.utc).date()
            held_qty = _qty_held_on_date(tx_list, ex_dt)
            if held_qty <= 1e-6:
                continue
            net_val = round(amt * held_qty, 2)
            if net_val <= 0:
                continue
            pay_iso = ex_dt.strftime("%Y-%m-%d")
            raw_key = f"yahoo_div|{pay_iso}|{tk}|{round(amt, 4)}"
            h = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:24]
            if h in existing_hashes:
                skipped += 1
                continue
            existing_hashes.add(h)
            existing_divs.append(
                {
                    "id": str(uuid.uuid4()),
                    "payDate": pay_iso,
                    "ticker": tk,
                    "assetClass": ac,
                    "type": "rendimento" if ac == "fii" else "dividendo",
                    "quantity": round(held_qty, 6),
                    "unitValue": round(amt, 6),
                    "netValue": net_val,
                    "source": "yahoo_sync",
                    "importHash": h,
                }
            )
            added += 1

    vault_data["dividends"] = sorted(existing_divs, key=lambda d: str(d.get("payDate") or ""), reverse=True)
    return {"addedCount": added, "skippedDuplicates": skipped, "tickersChecked": len(by_tk)}


def _build_monthly_dividends_12m(dividends: list[dict[str, Any]]) -> list[dict[str, Any]]:
    months = _months_back_labels(12)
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


def _build_evolution_12m(
    transactions: list[dict[str, Any]],
    dividends: list[dict[str, Any]],
    current_total: float,
    total_invested: float,
) -> list[dict[str, Any]]:
    months = _months_back_labels(12)
    # Cumulative invested & cumulative dividends at end of each month
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(months):
        inv = 0.0
        for tx in transactions:
            tx_m = str(tx.get("date") or "")[:7]
            if not tx_m or tx_m > m:
                continue
            op = str(tx.get("operation") or "compra").lower()
            q = float(parse_pt_number(tx.get("quantity")) or 0.0)
            p = float(parse_pt_number(tx.get("unitPrice")) or 0.0)
            f = float(parse_pt_number(tx.get("fees")) or 0.0)
            if op in ("compra", "aplicacao"):
                inv += q * p + f
            elif op in ("venda", "resgate"):
                inv = max(0.0, inv - q * p)

        cum_div = sum(
            float(parse_pt_number(d.get("netValue")) or 0.0)
            for d in dividends
            if str(d.get("payDate") or "")[:7] <= m
        )

        # Smoothly interpolate mark-to-market ratio up to today's actual portfolio total
        if idx == len(months) - 1:
            est_val = current_total
            inv = total_invested if total_invested > 0 else inv
        elif total_invested > 0:
            ratio = current_total / total_invested
            progress = (idx + 1) / len(months)
            blended_ratio = 1.0 + (ratio - 1.0) * progress
            est_val = inv * blended_ratio
        else:
            est_val = inv

        out.append(
            {
                "month": m,
                "label": f"{m[5:7]}/{m[2:4]}",
                "invested": round(inv, 2),
                "equity": round(est_val, 2),
                "cumulativeDividends": round(cum_div, 2),
            }
        )
    return out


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
) -> dict[str, Any]:
    txs = list(vault_data.get("transactions") or [])
    divs = list(vault_data.get("dividends") or [])
    targets = vault_data.get("targets") or {"byClass": {}}

    var_tickers = list(
        {
            str(tx.get("ticker") or "").strip().upper()
            for tx in txs
            if str(tx.get("assetClass") or "").lower() != "renda_fixa" and tx.get("ticker")
        }
    )

    has_tesouro = any(
        str(tx.get("assetClass") or "").lower() == "renda_fixa"
        and "TESOURO" in f"{tx.get('ticker', '')} {tx.get('name', '')}".upper()
        for tx in txs
    )

    macro_rates, quotes_map, tesouro_catalog = await asyncio.gather(
        get_bcb_macro_rates(),
        fetch_live_quotes_for_tickers(root_dir, var_tickers, force_refresh=refresh_quotes) if var_tickers else asyncio.sleep(0, result={}),
        get_tesouro_direto_catalog(root_dir, force_refresh=refresh_quotes) if has_tesouro else asyncio.sleep(0, result={}),
    )

    stocks_cache = read_json_file(Path(root_dir) / "data" / "stocks_cache.json") or {}
    stocks_by_tk = {s["ticker"]: s for s in (stocks_cache.get("stocks") or [])}

    holdings = compute_holdings_from_ledger(
        txs,
        divs,
        quotes_map,
        macro_rates,
        stocks_by_tk,
        tesouro_catalog=tesouro_catalog,
    )

    total_value = round(sum(h["currentValue"] for h in holdings), 2)
    total_invested = round(sum(h["invested"] for h in holdings), 2)
    capital_gain = round(total_value - total_invested, 2)
    capital_gain_pct = round((capital_gain / total_invested) * 100.0, 2) if total_invested > 0 else 0.0
    total_div = round(sum(float(parse_pt_number(d.get("netValue")) or 0.0) for d in divs), 2)
    cut_12m = date.today() - timedelta(days=365)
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
    }

    # Allocation by Asset Class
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

    # Allocation by Sector / Segment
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

    return {
        "kpis": kpis,
        "macro": macro_rates,
        "holdings": holdings,
        "allocationByClass": alloc_class,
        "allocationBySector": alloc_sector,
        "monthlyDividends12m": _build_monthly_dividends_12m(divs),
        "evolution12m": _build_evolution_12m(txs, divs, total_value, total_invested),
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


def export_portfolio_csv(holdings: list[dict[str, Any]]) -> bytes:
    def _fmt(v: Any) -> str:
        if v is None:
            return ""
        return str(v).replace(".", ",")

    lines = [
        "Ticker;Nome;Classe;Setor;Quantidade;Preco_Medio;Cotacao_Atual;Valor_Aplicado;Saldo_Atual;Lucro_Prejuizo;Rentabilidade_Pct;Proventos_Total;Proventos_12M;YoC_Pct;Peso_Pct"
    ]
    for h in holdings:
        lines.append(
            ";".join(
                [
                    str(h.get("ticker") or ""),
                    str(h.get("name") or "").replace(";", ","),
                    str(h.get("assetClassLabel") or ""),
                    str(h.get("sector") or "").replace(";", ","),
                    _fmt(h.get("quantity")),
                    _fmt(h.get("avgPrice")),
                    _fmt(h.get("currentPrice")),
                    _fmt(h.get("invested")),
                    _fmt(h.get("currentValue")),
                    _fmt(h.get("capitalGain")),
                    _fmt(h.get("capitalGainPct")),
                    _fmt(h.get("dividendsTotal")),
                    _fmt(h.get("dividends12m")),
                    _fmt(h.get("yocPct")),
                    _fmt(h.get("weightPct")),
                ]
            )
        )
    return "\r\n".join(lines).encode("utf-8-sig")
