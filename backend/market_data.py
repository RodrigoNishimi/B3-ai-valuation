from __future__ import annotations

import asyncio
import ipaddress
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup

from backend.database import read_tiered_cache
from backend.storage import ensure_directory, read_json_file, write_json_file
from backend.time_utils import BRT, now_brt, sanitize_http_url, sanitize_ticker
from backend.valuation import get_segment_info, parse_pt_number

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, */*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
}


def _is_private_or_local_host(hostname: str) -> bool:
    h = str(hostname or "").strip().lower().rstrip(".")
    if not h or h == "localhost" or h.endswith((".local", ".internal", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return bool(
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        )
    except ValueError:
        return False


async def _ssrf_guard_request(request: httpx.Request) -> None:
    if request.url.scheme.lower() != "https":
        raise httpx.UnsupportedProtocol("Destino HTTP bloqueado pela política de segurança.")
    if _is_private_or_local_host(request.url.host or ""):
        raise httpx.UnsupportedProtocol("Destino interno/local bloqueado pela política de segurança.")


def create_async_client(timeout: float = 15.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers=DEFAULT_HEADERS,
        timeout=httpx.Timeout(timeout),
        follow_redirects=True,
        max_redirects=5,
        event_hooks={"request": [_ssrf_guard_request]},
    )


async def fetch_bytes_limited(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> tuple[int, bytes]:
    kwargs: dict[str, Any] = {}
    if headers is not None:
        kwargs["headers"] = headers
    if params is not None:
        kwargs["params"] = params
    if timeout is not None:
        kwargs["timeout"] = timeout
    buf = bytearray()
    async with client.stream("GET", url, **kwargs) as resp:
        status = int(resp.status_code)
        if status >= 400:
            return status, b""
        async for chunk in resp.aiter_bytes(65536):
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ValueError(f"Resposta externa excedeu o limite de {max_bytes} bytes.")
        return status, bytes(buf)


def _now_iso_local() -> str:
    return now_brt().isoformat(timespec="seconds")


async def get_bcb_selic(client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    url = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.432/dados/ultimos/1?formato=json"
    owns_client = client is None
    if owns_client:
        client = create_async_client(timeout=8.0)
    try:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
        item = data[0] if isinstance(data, list) else data
        val = parse_pt_number(item.get("valor"))
        if val is not None and val > 0:
            return {
                "rate": round(val, 2),
                "date": str(item.get("data") or ""),
                "source": "BCB SGS 432",
            }
    except Exception:
        pass
    finally:
        if owns_client and client is not None:
            await client.aclose()
    return {
        "rate": 13.75,
        "date": now_brt().strftime("%d/%m/%Y"),
        "source": "Fallback",
    }


async def get_brapi_logos_and_quotes(client: httpx.AsyncClient | None = None) -> dict[str, dict[str, Any]]:
    url = "https://brapi.dev/api/quote/list?type=stock&limit=600"
    result: dict[str, dict[str, Any]] = {}
    owns_client = client is None
    if owns_client:
        client = create_async_client(timeout=15.0)
    try:
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()
        for st in payload.get("stocks") or []:
            tk = str(st.get("stock") or "").strip().upper()
            if not tk:
                continue
            result[tk] = {
                "name": str(st.get("name") or "").strip(),
                "logo": str(st.get("logo") or ""),
                "change": parse_pt_number(st.get("change")),
                "volume": parse_pt_number(st.get("volume")),
                "marketCap": parse_pt_number(st.get("market_cap")),
                "close": parse_pt_number(st.get("close")),
                "sector": str(st.get("sector") or ""),
                "subsector": str(st.get("subsector") or ""),
            }
    except Exception:
        pass
    finally:
        if owns_client and client is not None:
            await client.aclose()
    return result


async def get_fundamentus_table(client: httpx.AsyncClient | None = None) -> list[dict[str, Any]]:
    url = "https://www.fundamentus.com.br/resultado.php"
    owns_client = client is None
    if owns_client:
        client = create_async_client(timeout=20.0)
    try:
        resp = await client.get(url)
        resp.raise_for_status()
        html = resp.content.decode("latin-1", errors="replace")
    finally:
        if owns_client and client is not None:
            await client.aclose()

    soup = BeautifulSoup(html, "lxml")
    tbody = soup.find("tbody") or soup
    rows_out: list[dict[str, Any]] = []
    for tr in tbody.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 22:
            continue
        tk = tds[0].get_text(strip=True).upper()
        if not tk:
            continue

        def cell(idx: int) -> float | None:
            return parse_pt_number(tds[idx].get_text(strip=True))

        rows_out.append(
            {
                "ticker": tk,
                "price": cell(1),
                "pl": cell(2),
                "pvp": cell(3),
                "dy": cell(5),
                "pEbit": cell(8),
                "evEbit": cell(10),
                "evEbitda": cell(11),
                "margemLiquida": cell(14),
                "roic": cell(16),
                "roe": cell(17),
                "liquidez": cell(18),
                "patrimLiq": cell(19),
                "dlPl": cell(20),
                "crescRec5a": cell(21),
            }
        )

    if len(rows_out) < 50:
        raise RuntimeError(f"Fundamentus retornou poucas ações ({len(rows_out)}).")
    return rows_out


async def sync_all_market_data(root_dir: str | Path) -> dict[str, Any]:
    data_dir = ensure_directory(Path(root_dir) / "data")
    async with create_async_client(timeout=20.0) as client:
        selic_info, fund_rows, brapi_map = await asyncio.gather(
            get_bcb_selic(client),
            get_fundamentus_table(client),
            get_brapi_logos_and_quotes(client),
        )

    prior_by_tk: dict[str, dict[str, Any]] = {}
    if not brapi_map:
        prior_cache = read_tiered_cache(
            root_dir,
            data_dir / "stocks_cache.json",
            "stocks_cache",
            max_age_hours=168.0,
            expected_type=dict,
        )
        if isinstance(prior_cache, dict):
            prior_by_tk = {
                str(s.get("ticker")): s
                for s in (prior_cache.get("stocks") or [])
                if isinstance(s, dict) and s.get("ticker")
            }

    merged: list[dict[str, Any]] = []
    for row in fund_rows:
        tk = row["ticker"]
        brapi = brapi_map.get(tk)
        prev = prior_by_tk.get(tk)

        brapi_close = brapi.get("close") if brapi else None
        price = brapi_close if (brapi_close is not None and brapi_close > 0) else row["price"]
        if price is None or price <= 0:
            continue

        liquidez = row["liquidez"] if row["liquidez"] is not None else 0.0
        if liquidez <= 0 and not brapi:
            continue

        pl = row["pl"]
        dy = row["dy"]
        pvp = row["pvp"]
        roe = row["roe"]
        roic = row["roic"]
        p_ebit = row["pEbit"]
        ev_ebit = row["evEbit"]
        ev_ebitda = row["evEbitda"]
        patrim_liq = row["patrimLiq"]
        dl_pl = row["dlPl"]
        cresc_rec_5a = row["crescRec5a"]

        lpa = round(price / pl, 2) if (pl is not None and abs(pl) > 0.01) else None
        vpa = round(price / pvp, 2) if (pvp is not None and abs(pvp) > 0.01) else None

        dl_ebitda: float | None = None
        dl_ebit: float | None = None
        if ev_ebit is not None and p_ebit is not None and p_ebit > 0 and ev_ebit > 0:
            dl_ebit = round(ev_ebit - p_ebit, 2)
            if ev_ebitda is not None and ev_ebitda > 0:
                ratio = ev_ebitda / ev_ebit
                if 0.05 < ratio < 3.0:
                    dl_ebitda = round((ev_ebit - p_ebit) * ratio, 2)

        margem_liq = row["margemLiquida"]
        if margem_liq is not None and margem_liq == 0:
            margem_liq = None

        if brapi:
            sector = brapi.get("sector") or ""
            subsector = brapi.get("subsector") or ""
            company_name = brapi.get("name") or tk
            seg_info = get_segment_info(sector=sector, subsector=subsector, segment=company_name)
            brapi_logo = sanitize_http_url(brapi.get("logo") or "")
            logo = brapi_logo if brapi_logo else f"https://icons.brapi.dev/icons/{tk}.svg"
            change = round(brapi["change"], 2) if brapi.get("change") is not None else 0.0
        elif prev:
            sector = str(prev.get("sector") or "")
            subsector = str(prev.get("subsector") or "")
            company_name = str(prev.get("companyName") or tk)
            seg_info = {
                "label": str(prev.get("segmentoLabel") or "Outros"),
                "color": str(prev.get("segmentoColor") or "#94a3b8"),
                "isBesst": bool(prev.get("isBesst")),
            }
            prev_logo = sanitize_http_url(prev.get("logo") or "")
            logo = prev_logo if prev_logo else f"https://icons.brapi.dev/icons/{tk}.svg"
            change = round(float(prev.get("change") or 0.0), 2)
        else:
            sector = ""
            subsector = ""
            company_name = tk
            seg_info = get_segment_info(sector="", subsector="", segment=tk)
            logo = f"https://icons.brapi.dev/icons/{tk}.svg"
            change = 0.0

        valor_mercado = 0.0
        if brapi and brapi.get("marketCap") and brapi["marketCap"] > 0:
            valor_mercado = float(brapi["marketCap"])
        elif pvp is not None and pvp > 0 and patrim_liq is not None and patrim_liq > 0:
            valor_mercado = round(pvp * patrim_liq, 2)

        num_papeis = int(round(valor_mercado / price)) if (valor_mercado > 0 and price > 0) else 0
        dpa12m = round(price * (dy / 100.0), 4) if (dy is not None and dy > 0) else 0.0

        receitas_cagr5 = round(cresc_rec_5a, 2) if (cresc_rec_5a is not None and cresc_rec_5a != 0) else None

        fcl_per_share = 0.0
        if lpa is not None and lpa > 0:
            if seg_info["label"] in {"Seguradora", "Bancos", "Holding", "Serv. Financeiros"}:
                fcl_per_share = round(lpa * 0.90, 4)
            else:
                fcl_per_share = round(lpa * 0.80, 4)

        merged.append(
            {
                "ticker": tk,
                "companyName": company_name,
                "price": round(price, 2),
                "change": change,
                "dy": round(dy, 2) if dy is not None else None,
                "pl": round(pl, 2) if pl is not None else None,
                "pvp": round(pvp, 2) if pvp is not None else None,
                "vpa": vpa,
                "lpa": lpa,
                "dpa12m": dpa12m,
                "fclPerShare": fcl_per_share,
                "margemLiquida": round(margem_liq, 2) if margem_liq is not None else None,
                "roe": round(roe, 2) if roe is not None else None,
                "roic": round(roic, 2) if roic is not None else None,
                "dlEbit": dl_ebit,
                "dlEbitda": dl_ebitda,
                "dlPl": round(dl_pl, 2) if dl_pl is not None else None,
                "liquidez": round(liquidez, 2),
                "valorMercado": round(valor_mercado, 2),
                "numeroPapeis": num_papeis,
                "lucrosCagr5": None,
                "receitasCagr5": receitas_cagr5,
                "evEbitda": round(ev_ebitda, 2) if ev_ebitda is not None else None,
                "sector": sector,
                "subsector": subsector,
                "segment": subsector if subsector else sector,
                "segmentoLabel": seg_info["label"],
                "segmentoColor": seg_info["color"],
                "isBesst": seg_info["isBesst"],
                "logo": logo,
            }
        )

    payload = {
        "updatedAt": _now_iso_local(),
        "selic": selic_info["rate"],
        "selicDate": selic_info["date"],
        "count": len(merged),
        "sources": [
            "Fundamentus",
            "Brapi.dev",
            "Yahoo Finance",
            "CVM Dados Abertos",
            "Google News RSS",
            "Banco Central (Selic)",
        ],
        "stocks": merged,
    }
    write_json_file(data_dir / "stocks_cache.json", payload)
    return payload


async def _fetch_yahoo_deep_dive(client: httpx.AsyncClient, tk: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "yearlyDivs": [],
        "dpa5yAvg": None,
        "dpa5yClosedAvg": None,
        "dpa12mYahoo": None,
        "yahooLastDate": "",
        "priceHistory": [],
    }
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}.SA?interval=1mo&range=6y&events=div"
        resp = await client.get(url, timeout=12.0)
        resp.raise_for_status()
        res = resp.json()["chart"]["result"][0]

        rm_time = (res.get("meta") or {}).get("regularMarketTime")
        if rm_time:
            out["yahooLastDate"] = (
                datetime.fromtimestamp(int(rm_time), tz=timezone.utc).astimezone(BRT).strftime("%d/%m/%Y %H:%M")
            )

        ts_list = res.get("timestamp") or []
        quotes = (res.get("indicators") or {}).get("quote") or []
        close_list = quotes[0].get("close") if quotes else []
        if ts_list and close_list:
            hist: list[dict[str, Any]] = []
            for ts, c in zip(ts_list, close_list):
                if c is not None:
                    dt_str = datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m")
                    hist.append({"date": dt_str, "close": round(float(c), 2)})
            out["priceHistory"] = hist

        divs = (res.get("events") or {}).get("dividends") or {}
        if divs:
            by_year: dict[int, float] = {}
            now_utc = datetime.now(timezone.utc)
            cut_12m = int((now_utc - timedelta(days=365)).timestamp())
            cut_60m = int((now_utc - timedelta(days=1826)).timestamp())
            sum_12m = 0.0
            sum_60m = 0.0
            for ev in divs.values():
                amt = float(ev["amount"])
                ts = int(ev["date"])
                yr = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(BRT).year
                by_year[yr] = by_year.get(yr, 0.0) + amt
                if ts >= cut_12m:
                    sum_12m += amt
                if ts >= cut_60m:
                    sum_60m += amt

            sorted_years = sorted(by_year.keys())
            out["yearlyDivs"] = [{"year": yr, "total": round(by_year[yr], 4)} for yr in sorted_years]
            if sum_60m > 0:
                out["dpa5yAvg"] = round(sum_60m / 5.0, 4)

            cur_year = now_brt().year
            full_years = [y for y in sorted_years if y < cur_year][-5:] or sorted_years[-5:]
            if full_years:
                out["dpa5yClosedAvg"] = round(sum(by_year[y] for y in full_years) / len(full_years), 4)
            if sum_12m > 0:
                out["dpa12mYahoo"] = round(sum_12m, 4)
    except Exception:
        pass
    return out


async def _fetch_fundamentus_details(client: httpx.AsyncClient, tk: str) -> dict[str, Any]:
    fund: dict[str, Any] = {
        "numeroPapeis": None,
        "numeroPapeisRaw": None,
        "unitFactor": 1,
        "lucroLiquido12m": None,
        "lucroLiquido3m": None,
        "ebit12m": None,
        "ebit3m": None,
        "receitaLiquida12m": None,
        "receitaLiquida3m": None,
        "dividaBruta": None,
        "dividaLiquida": None,
        "patrimonioLiq": None,
        "disponibilidades": None,
        "valorMercado": None,
        "cotacao": None,
        "lpa": None,
        "dataUltCot": "",
        "ultimoBalanco": "",
    }
    try:
        url = f"https://www.fundamentus.com.br/detalhes.php?papel={tk}"
        resp = await client.get(url, timeout=12.0)
        resp.raise_for_status()
        html = resp.content.decode("latin-1", errors="replace")
        soup = BeautifulSoup(html, "lxml")

        seen_lucro = False
        seen_ebit = False
        seen_rec = False

        for td_label in soup.find_all("td", class_=lambda c: c and "label" in c):
            td_data = td_label.find_next_sibling("td", class_=lambda c: c and "data" in c)
            if not td_data:
                continue
            lbl = td_label.get_text(" ", strip=True)
            lbl = re.sub(r"^\?\s*", "", lbl)
            lbl = re.sub(r"\s+", " ", lbl).strip()
            val_raw = re.sub(r"\s+", " ", td_data.get_text(" ", strip=True)).strip()

            if lbl == "Nro. Ações":
                fund["numeroPapeis"] = parse_pt_number(val_raw)
            elif lbl == "Valor de mercado":
                fund["valorMercado"] = parse_pt_number(val_raw)
            elif lbl == "Cotação":
                fund["cotacao"] = parse_pt_number(val_raw)
            elif lbl == "LPA":
                fund["lpa"] = parse_pt_number(val_raw)
            elif lbl == "Data últ cot":
                fund["dataUltCot"] = val_raw
            elif lbl == "Últ balanço processado":
                fund["ultimoBalanco"] = val_raw
            elif lbl == "Dív. Bruta":
                fund["dividaBruta"] = parse_pt_number(val_raw)
            elif lbl == "Dív. Líquida":
                fund["dividaLiquida"] = parse_pt_number(val_raw)
            elif lbl == "Patrim. Líq":
                fund["patrimonioLiq"] = parse_pt_number(val_raw)
            elif lbl == "Disponibilidades":
                fund["disponibilidades"] = parse_pt_number(val_raw)
            elif lbl == "Lucro Líquido":
                if not seen_lucro:
                    fund["lucroLiquido12m"] = parse_pt_number(val_raw)
                    seen_lucro = True
                elif fund["lucroLiquido3m"] is None:
                    fund["lucroLiquido3m"] = parse_pt_number(val_raw)
            elif lbl == "EBIT":
                if not seen_ebit:
                    fund["ebit12m"] = parse_pt_number(val_raw)
                    seen_ebit = True
                elif fund["ebit3m"] is None:
                    fund["ebit3m"] = parse_pt_number(val_raw)
            elif lbl == "Receita Líquida":
                if not seen_rec:
                    fund["receitaLiquida12m"] = parse_pt_number(val_raw)
                    seen_rec = True
                elif fund["receitaLiquida3m"] is None:
                    fund["receitaLiquida3m"] = parse_pt_number(val_raw)

        # Ajuste de Units (*11, ex: TAEE11 = 1 ON + 2 PN)
        if (
            tk.endswith("11")
            and fund["numeroPapeis"]
            and fund["numeroPapeis"] > 0
            and fund["valorMercado"]
            and fund["valorMercado"] > 0
            and fund["cotacao"]
            and fund["cotacao"] > 0
        ):
            est_units = fund["valorMercado"] / fund["cotacao"]
            if est_units > 0:
                unit_factor = int(round(fund["numeroPapeis"] / est_units))
                if 2 <= unit_factor <= 20:
                    fund["numeroPapeisRaw"] = fund["numeroPapeis"]
                    fund["numeroPapeis"] = round(fund["numeroPapeis"] / unit_factor)
                    fund["unitFactor"] = unit_factor
    except Exception:
        pass
    return fund


async def get_stock_deep_dive(root_dir: str | Path, ticker: str) -> dict[str, Any]:
    tk = sanitize_ticker(ticker)
    details_dir = ensure_directory(Path(root_dir) / "data" / "details")
    cache_path = (details_dir / f"{tk}.json").resolve()
    if not cache_path.is_relative_to(details_dir.resolve()):
        raise ValueError("Ticker inválido.")

    if cache_path.exists():
        age_hours = (datetime.now().timestamp() - cache_path.stat().st_mtime) / 3600.0
        if age_hours < 1.0:
            cached = read_json_file(cache_path)
            if (
                isinstance(cached, dict)
                and isinstance(cached.get("fundamentus"), dict)
                and "lucroLiquido3m" in cached["fundamentus"]
            ):
                return cached

    async with create_async_client(timeout=12.0) as client:
        yahoo_data, fund_details = await asyncio.gather(
            _fetch_yahoo_deep_dive(client, tk),
            _fetch_fundamentus_details(client, tk),
        )

    result = {
        "ticker": tk,
        "fetchedAt": _now_iso_local(),
        **yahoo_data,
        "fundamentus": fund_details,
    }
    write_json_file(cache_path, result)
    return result


async def _yahoo_price_check(client: httpx.AsyncClient, stock: dict[str, Any]) -> dict[str, Any]:
    tk = stock["ticker"]
    cache_price = float(stock["price"])
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}.SA?interval=1d&range=5d"
        resp = await client.get(url, timeout=8.0)
        resp.raise_for_status()
        meta = resp.json()["chart"]["result"][0]["meta"]
        y_price = round(float(meta["regularMarketPrice"]), 2)
        y_date = (
            datetime.fromtimestamp(int(meta["regularMarketTime"]), tz=timezone.utc)
            .astimezone(BRT)
            .strftime("%d/%m/%Y %H:%M")
        )
        diff = round(cache_price - y_price, 2)
        diff_pct = round((diff / y_price) * 100.0, 2) if y_price > 0 else 0.0
        return {
            "ticker": tk,
            "cachePrice": cache_price,
            "yahooPrice": y_price,
            "diff": diff,
            "diffPct": diff_pct,
            "yahooDate": y_date,
        }
    except Exception as exc:
        return {"ticker": tk, "cachePrice": cache_price, "error": str(exc)}


async def test_market_data_quality(root_dir: str | Path, include_live: bool = False) -> dict[str, Any]:
    cache_path = Path(root_dir) / "data" / "stocks_cache.json"
    cache = read_tiered_cache(root_dir, cache_path, "stocks_cache", max_age_hours=168.0, expected_type=dict)
    if not cache or not cache.get("stocks"):
        return {"ok": False, "error": "Cache de ações não encontrado."}

    stocks: list[dict[str, Any]] = list(cache["stocks"])
    cache_age_hours: float | None = None
    try:
        updated_dt = datetime.fromisoformat(str(cache["updatedAt"]))
        now_dt = datetime.now(updated_dt.tzinfo) if updated_dt.tzinfo else datetime.now()
        cache_age_hours = round((now_dt - updated_dt).total_seconds() / 3600.0, 2)
    except Exception:
        pass

    counts: dict[str, int] = {}
    for s in stocks:
        tk = s["ticker"]
        counts[tk] = counts.get(tk, 0) + 1
    dup_tickers = [tk for tk, c in counts.items() if c > 1]

    invalid_price = [s["ticker"] for s in stocks if s.get("price") is None or float(s["price"]) <= 0]
    replacement_char = [
        s["ticker"]
        for s in stocks
        if "\ufffd" in str(s.get("companyName") or "") or "\ufffd" in str(s.get("segment") or "")
    ]
    missing_name = [s["ticker"] for s in stocks if s.get("companyName") == s.get("ticker")]
    extreme_dy = [
        {"ticker": s["ticker"], "dy": s.get("dy"), "liquidez": s.get("liquidez")}
        for s in stocks
        if s.get("dy") is not None and (float(s["dy"]) < 0 or float(s["dy"]) > 50)
    ]
    extreme_dl = [
        {"ticker": s["ticker"], "dlEbitda": s.get("dlEbitda"), "segmento": s.get("segmentoLabel")}
        for s in stocks
        if s.get("dlEbitda") is not None and abs(float(s["dlEbitda"])) > 20
    ]
    negative_pl_count = sum(1 for s in stocks if s.get("pl") is not None and float(s["pl"]) < 0)

    live_checks: list[dict[str, Any]] = []
    live_selic: float | None = None
    if include_live:
        sample_tks = ["BBSE3", "PETR4", "ITSA4", "VALE3", "WEGE3", "TAEE11"]
        by_tk = {s["ticker"]: s for s in stocks}
        async with create_async_client(timeout=8.0) as client:
            bcb_task = get_bcb_selic(client)
            check_tasks = [_yahoo_price_check(client, by_tk[tk]) for tk in sample_tks if tk in by_tk]
            results = await asyncio.gather(bcb_task, *check_tasks)
        live_selic = results[0]["rate"]
        live_checks = list(results[1:])

    ok = (
        len(stocks) >= 200
        and len(dup_tickers) == 0
        and len(invalid_price) == 0
        and len(replacement_char) == 0
    )

    return {
        "ok": ok,
        "count": len(stocks),
        "updatedAt": cache.get("updatedAt"),
        "cacheAgeHours": cache_age_hours,
        "selic": cache.get("selic"),
        "selicDate": cache.get("selicDate"),
        "liveSelic": live_selic,
        "duplicateTickers": dup_tickers,
        "invalidPriceTickers": invalid_price,
        "replacementCharCount": len(replacement_char),
        "missingNameCount": len(missing_name),
        "negativePlCount": negative_pl_count,
        "extremeDy": extreme_dy,
        "extremeDlEbitda": extreme_dl,
        "livePriceChecks": live_checks,
    }
