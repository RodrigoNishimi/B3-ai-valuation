from __future__ import annotations

import asyncio
import csv
import io
import re
import time
import unicodedata
import urllib.parse
import zipfile
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import defusedxml.ElementTree as ET
import httpx
from bs4 import BeautifulSoup

from backend.database import read_tiered_cache, write_tiered_cache
from backend.market_data import BRT, create_async_client, fetch_bytes_limited, get_stock_deep_dive
from backend.storage import ensure_directory, read_json_file, write_json_file
from backend.time_utils import now_brt, sanitize_http_url, sanitize_ticker
from backend.valuation import format_pt_compact_money, format_pt_num, parse_pt_number

_CVM_INDEX_MEM: dict[tuple[int, str], tuple[float, list[dict[str, Any]]]] = {}
_CVM_LOCKS: dict[int, asyncio.Lock] = {}


def _get_cvm_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = id(loop)
    lock = _CVM_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _CVM_LOCKS[key] = lock
    return lock

_CVM_CAT_RE = re.compile(
    r"Fato Relevante|Aviso aos Acionistas|Comunicado ao Mercado|Dados Econ|Relat.rio Proventos",
    re.IGNORECASE,
)

_STOPWORDS_RE = re.compile(
    r"\b(COMPANHIA|DE|DA|DO|DOS|DAS|E|PARTICIPACOES|PARTICIPACAO|HOLDING|HOLDINGS|"
    r"BRASIL|BRASILEIRA|BRASILEIRO|EMPREENDIMENTOS|ENERGIA|ELETRICA|TRANSMISSORA|"
    r"SEGURIDADE|SEGUROS|BANCO|FINANCEIRA)\b"
)


def normalize_company_match_name(name: str) -> dict[str, str]:
    if not name or not str(name).strip():
        return {"full": "", "core": ""}
    decomposed = unicodedata.normalize("NFKD", str(name))
    ascii_txt = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    x = ascii_txt.upper()
    x = re.sub(r"[^A-Z0-9 ]", " ", x)
    x = re.sub(r"\bBCO\b", "BANCO", x)
    x = re.sub(r"\bCIA\b", "COMPANHIA", x)
    x = re.sub(r"\bENERG\b", "ENERGETICA", x)
    x = re.sub(r"\s+", " ", x).strip()

    full = re.sub(r"\b(S A|SA)\b", " ", x)
    full = re.sub(r"\s+", " ", full).strip()
    core = _STOPWORDS_RE.sub(" ", full)
    core = re.sub(r"\s+", " ", core).strip()
    return {"full": full, "core": core}


_MAX_CVM_ZIP_BYTES = 35 * 1024 * 1024  # 35 MB
_MAX_CVM_CSV_BYTES = 120 * 1024 * 1024  # 120 MB
_MAX_CVM_ROWS = 500_000


def _parse_cvm_zip_bytes(zip_bytes: bytes) -> list[dict[str, Any]]:
    by_comp: dict[str, list[dict[str, str]]] = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        infos = [i for i in zf.infolist() if i.filename.lower().endswith(".csv")]
        if not infos:
            return []
        csv_info = infos[0]
        cname = csv_info.filename or ""
        if "\x00" in cname or "\\" in cname or cname.startswith("/") or ".." in cname.split("/"):
            return []
        if csv_info.file_size > _MAX_CVM_CSV_BYTES:
            return []
        with zf.open(csv_info) as raw_fh:
            raw_csv = raw_fh.read(_MAX_CVM_CSV_BYTES + 1)
            if len(raw_csv) > _MAX_CVM_CSV_BYTES:
                return []
            text_fh = io.TextIOWrapper(io.BytesIO(raw_csv), encoding="latin-1", errors="replace", newline="")
            reader = csv.reader(text_fh, delimiter=";")
            next(reader, None)  # header
            row_count = 0
            for cols in reader:
                row_count += 1
                if row_count > _MAX_CVM_ROWS:
                    break
                if len(cols) < 13:
                    continue
                cat = cols[4].strip()
                if not _CVM_CAT_RE.search(cat):
                    continue
                comp_name = cols[1].strip()
                if not comp_name:
                    continue
                iso_date = cols[8].strip()
                disp_date = iso_date
                m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", iso_date)
                if m:
                    disp_date = f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
                type_txt = cols[5].strip()
                subj_txt = (cols[7].strip() or cols[6].strip() or type_txt)[:180]
                if type_txt == subj_txt:
                    type_txt = ""
                link_url = sanitize_http_url(cols[12].strip())
                by_comp.setdefault(comp_name, []).append(
                    {
                        "isoDate": iso_date,
                        "date": disp_date,
                        "category": cat,
                        "type": type_txt,
                        "subject": subj_txt,
                        "url": link_url,
                    }
                )

    cutoff_iso = (now_brt() - timedelta(days=270)).strftime("%Y-%m-%d")
    out: list[dict[str, Any]] = []
    for comp_name, filings in by_comp.items():
        norm = normalize_company_match_name(comp_name)
        filings.sort(key=lambda f: f["isoDate"], reverse=True)
        seen_keys: set[tuple[str, str, str]] = set()
        deduped: list[dict[str, str]] = []
        for f in filings:
            dk = (f["isoDate"], f["category"], f["subject"])
            if dk in seen_keys:
                continue
            seen_keys.add(dk)
            deduped.append(f)
        recent = [f for f in deduped if f["isoDate"] >= cutoff_iso]
        kept = recent[:8] if recent else deduped[:2]
        out.append(
            {
                "raw": comp_name,
                "full": norm["full"],
                "core": norm["core"],
                "filings": kept,
            }
        )
    return out


async def get_cvm_recent_filings_index(
    root_dir: str | Path = "",
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    yr = now_brt().year
    mem_key = (yr, str(root_dir or ""))
    if isinstance(_CVM_INDEX_MEM, dict):
        mem_entry = _CVM_INDEX_MEM.get(mem_key)
        if not force_refresh and mem_entry and (time.time() - mem_entry[0]) < 24 * 3600:
            return mem_entry[1]

    async with _get_cvm_lock():
        if isinstance(_CVM_INDEX_MEM, dict):
            mem_entry = _CVM_INDEX_MEM.get(mem_key)
            if not force_refresh and mem_entry and (time.time() - mem_entry[0]) < 24 * 3600:
                return mem_entry[1]

        cache_path = Path(root_dir) / "data" / f"cvm_ipe_{yr}.json" if root_dir else None

        if not force_refresh and root_dir:
            cached = read_tiered_cache(
                root_dir,
                cache_path,
                f"cvm_ipe_{yr}",
                max_age_hours=24.0,
                expected_type=list,
            )
            if isinstance(cached, list) and len(cached) > 0:
                if isinstance(_CVM_INDEX_MEM, dict):
                    _CVM_INDEX_MEM[mem_key] = (time.time(), cached)
                return cached

        zip_bytes: bytes | None = None
        async with create_async_client(timeout=25.0) as client:
            for try_yr in (yr, yr - 1):
                url = f"https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_{try_yr}.zip"
                try:
                    status, data = await fetch_bytes_limited(client, url, max_bytes=_MAX_CVM_ZIP_BYTES)
                    if status == 200 and len(data) > 1024:
                        zip_bytes = data
                        break
                except Exception:
                    continue

        if not zip_bytes:
            return []

        try:
            index_list = await asyncio.to_thread(_parse_cvm_zip_bytes, zip_bytes)
        except Exception:
            return []

        if root_dir and index_list:
            write_tiered_cache(root_dir, cache_path, f"cvm_ipe_{yr}", index_list)
        if isinstance(_CVM_INDEX_MEM, dict):
            _CVM_INDEX_MEM[mem_key] = (time.time(), index_list)
        return index_list


def find_cvm_company_filings(
    cvm_index: list[dict[str, Any]] | None,
    company_name: str,
    ticker: str = "",
    limit: int = 8,
) -> list[dict[str, Any]]:
    if not cvm_index:
        return []
    st = normalize_company_match_name(company_name)
    st_full = st["full"]
    if not st_full:
        return []

    hit: dict[str, Any] | None = None
    # 1. Exact normalized match
    for c in cvm_index:
        if c.get("full") == st_full:
            hit = c
            break

    # 2. Prefix match (min 6 chars)
    if hit is None and len(st_full) >= 6:
        pref_matches = [
            c
            for c in cvm_index
            if c.get("full")
            and len(c["full"]) >= 6
            and (c["full"].startswith(st_full) or st_full.startswith(c["full"]))
        ]
        if pref_matches:
            hit = min(pref_matches, key=lambda c: len(c["full"]))

    # 3. Word-overlap match against full normalized name
    if hit is None:
        words = [w for w in st["core"].split() if len(w) >= 3]
        if not words:
            words = [w for w in st_full.split() if len(w) >= 3]
        if words:
            word_patterns = [re.compile(rf"\b{re.escape(w)}\b") for w in words]
            best_score = 0
            best_len = 10**9
            for c in cvm_index:
                c_full = c.get("full") or ""
                sc = sum(1 for pat in word_patterns if pat.search(c_full))
                if sc > best_score or (sc == best_score and sc > 0 and len(c_full) < best_len):
                    best_score = sc
                    best_len = len(c_full)
                    hit = c
            if best_score < min(2, len(words)):
                hit = None

    if not hit or not isinstance(hit.get("filings"), list):
        return []
    return list(hit["filings"][:limit])


async def get_fundamentus_proventos(
    ticker: str,
    limit: int = 8,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    tk = sanitize_ticker(ticker)
    url = "https://www.fundamentus.com.br/proventos.php"
    owns_client = client is None
    if owns_client:
        client = create_async_client(timeout=10.0)
    try:
        status, raw = await fetch_bytes_limited(
            client, url, max_bytes=5 * 1024 * 1024, params={"papel": tk, "tipo": "2"}, timeout=10.0
        )
        if status != 200 or not raw:
            return []
        html = raw.decode("latin-1", errors="replace")
        soup = BeautifulSoup(html, "lxml")
        out: list[dict[str, Any]] = []
        for tr in soup.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) < 5:
                continue
            data_com = tds[0].get_text(strip=True)
            if not re.match(r"^\d{2}/\d{2}/\d{4}$", data_com):
                continue
            val_txt = tds[1].get_text(strip=True)
            tipo_txt = tds[2].get_text(strip=True)
            pgto_txt = tds[3].get_text(strip=True)
            por_acoes_txt = tds[4].get_text(strip=True)
            out.append(
                {
                    "dataCom": data_com,
                    "valor": parse_pt_number(val_txt),
                    "valorRaw": val_txt,
                    "tipo": tipo_txt,
                    "dataPagamento": pgto_txt,
                    "porAcoes": por_acoes_txt,
                }
            )
            if len(out) >= limit:
                break
        return out
    except Exception:
        return []
    finally:
        if owns_client and client is not None:
            await client.aclose()


async def get_google_news_rss(
    ticker: str,
    company_name: str = "",
    limit: int = 7,
    client: httpx.AsyncClient | None = None,
) -> list[dict[str, Any]]:
    tk = ticker.strip().upper()
    owns_client = client is None
    if owns_client:
        client = create_async_client(timeout=10.0)
    try:
        comp_term = ""
        if company_name and company_name.strip():
            norm = normalize_company_match_name(company_name)
            c_words = [w for w in norm["core"].split() if len(w) >= 3][:2]
            if c_words:
                comp_term = " ".join(c_words)

        if comp_term:
            q_raw = f'{tk} {comp_term} (resultado OR balanco OR dividendo OR "fato relevante" OR lucro)'
        else:
            q_raw = f'{tk} B3 (resultado OR dividendo OR "fato relevante" OR lucro)'

        q_enc = urllib.parse.quote(q_raw)
        url = f"https://news.google.com/rss/search?q={q_enc}&hl=pt-BR&gl=BR&ceid=BR:pt-419"
        status, raw = await fetch_bytes_limited(client, url, max_bytes=2 * 1024 * 1024, timeout=10.0)
        if status != 200 or not raw:
            return []
        xml_txt = raw.decode("utf-8", errors="replace")

        root = ET.fromstring(xml_txt)
        items = root.findall("./channel/item")
        if not items:
            return []

        cutoff = datetime.now(BRT) - timedelta(days=180)
        seen_titles: set[str] = set()
        parsed: list[dict[str, Any]] = []

        for it in items:
            title_el = it.find("title")
            src_el = it.find("source")
            pub_el = it.find("pubDate")
            link_el = it.find("link")

            raw_title = (title_el.text or "").strip() if title_el is not None else ""
            src_txt = (src_el.text or "").strip() if src_el is not None else ""
            clean_title = raw_title
            if src_txt and clean_title.endswith(f" - {src_txt}"):
                clean_title = clean_title[: -len(f" - {src_txt}")].strip()

            dedupe_key = re.sub(r"[^a-z0-9]", "", clean_title.lower())[:48]
            if not dedupe_key or dedupe_key in seen_titles:
                continue
            seen_titles.add(dedupe_key)

            disp_date = ""
            iso_date = ""
            is_recent = True
            if pub_el is not None and pub_el.text:
                try:
                    dt = parsedate_to_datetime(pub_el.text.strip())
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    dt_brt = dt.astimezone(BRT)
                    disp_date = dt_brt.strftime("%d/%m/%Y")
                    iso_date = dt_brt.strftime("%Y-%m-%dT%H:%M:%S")
                    is_recent = dt_brt >= cutoff
                except Exception:
                    pass

            link_txt = sanitize_http_url((link_el.text or "").strip() if link_el is not None else "")
            parsed.append(
                {
                    "title": clean_title,
                    "source": src_txt,
                    "date": disp_date,
                    "isoDate": iso_date,
                    "isRecent": is_recent,
                    "link": link_txt,
                }
            )

        recent = sorted((p for p in parsed if p["isRecent"]), key=lambda x: x["isoDate"], reverse=True)
        chosen = recent if len(recent) >= 2 else sorted(parsed, key=lambda x: x["isoDate"], reverse=True)
        return [
            {
                "title": p["title"],
                "source": p["source"],
                "date": p["date"],
                "isoDate": p["isoDate"],
                "link": p["link"],
            }
            for p in chosen[:limit]
        ]
    except Exception:
        return []
    finally:
        if owns_client and client is not None:
            await client.aclose()


async def get_stock_public_intel(
    root_dir: str | Path,
    ticker: str,
    company_name: str = "",
    include_proventos: bool = True,
    news_limit: int = 7,
    cvm_limit: int = 8,
    force_refresh: bool = False,
) -> dict[str, Any]:
    tk = sanitize_ticker(ticker)
    intel_dir = ensure_directory(Path(root_dir) / "data" / "intel_cache")
    cache_path = (intel_dir / f"{tk}.json").resolve()
    if not cache_path.is_relative_to(intel_dir.resolve()):
        raise ValueError("Ticker inválido.")

    existing_cached: dict[str, Any] | None = None
    if cache_path.exists():
        raw_existing = read_json_file(cache_path)
        if isinstance(raw_existing, dict):
            existing_cached = raw_existing
        if not force_refresh and existing_cached is not None:
            age_min = (time.time() - cache_path.stat().st_mtime) / 60.0
            if age_min < 240.0:
                has_prov = bool(existing_cached.get("proventosLoaded"))
                if not include_proventos or has_prov:
                    return existing_cached

    if not company_name or not company_name.strip():
        stock_cache = read_tiered_cache(
            root_dir,
            Path(root_dir) / "data" / "stocks_cache.json",
            "stocks_cache",
            max_age_hours=168.0,
            expected_type=dict,
        )
        if isinstance(stock_cache, dict):
            for st in stock_cache.get("stocks") or []:
                if st.get("ticker") == tk and st.get("companyName"):
                    company_name = str(st["companyName"])
                    break

    financials: dict[str, Any] | None = None
    proventos: list[dict[str, Any]] = []
    proventos_loaded = False
    sources: list[str] = []

    async with create_async_client(timeout=12.0) as client:
        # Never force-redownload the multi-MB CVM ZIP on individual ticker refresh
        cvm_task = get_cvm_recent_filings_index(root_dir=root_dir, force_refresh=False)
        news_task = get_google_news_rss(tk, company_name=company_name, limit=news_limit, client=client)

        if include_proventos:
            dd_task = get_stock_deep_dive(root_dir=root_dir, ticker=tk)
            prov_task = get_fundamentus_proventos(tk, limit=8, client=client)
            cvm_index, news, dd, proventos = await asyncio.gather(cvm_task, news_task, dd_task, prov_task)
            proventos_loaded = True
            fd = dd.get("fundamentus") if isinstance(dd, dict) else None
            if isinstance(fd, dict):
                financials = {
                    "ultimoBalanco": str(fd.get("ultimoBalanco") or ""),
                    "receitaLiquida12m": fd.get("receitaLiquida12m"),
                    "receitaLiquida3m": fd.get("receitaLiquida3m"),
                    "ebit12m": fd.get("ebit12m"),
                    "ebit3m": fd.get("ebit3m"),
                    "lucroLiquido12m": fd.get("lucroLiquido12m"),
                    "lucroLiquido3m": fd.get("lucroLiquido3m"),
                    "dividaBruta": fd.get("dividaBruta"),
                    "dividaLiquida": fd.get("dividaLiquida"),
                    "disponibilidades": fd.get("disponibilidades"),
                    "patrimonioLiq": fd.get("patrimonioLiq"),
                }
                if (
                    financials["ultimoBalanco"]
                    or financials["lucroLiquido3m"] is not None
                    or financials["lucroLiquido12m"] is not None
                ):
                    sources.append("Fundamentus Balanço 3M/12M")
            if proventos:
                sources.append("Fundamentus Proventos")
        else:
            cvm_index, news = await asyncio.gather(cvm_task, news_task)

    cvm_filings = find_cvm_company_filings(cvm_index, company_name=company_name, ticker=tk, limit=cvm_limit)
    if cvm_filings:
        sources.append("CVM Dados Abertos")
    if news:
        sources.append("Google News RSS")

    result = {
        "ticker": tk,
        "companyName": company_name,
        "fetchedAt": now_brt().strftime("%d/%m/%Y %H:%M"),
        "proventosLoaded": proventos_loaded,
        "financials": financials,
        "proventos": proventos,
        "cvmFilings": cvm_filings,
        "news": news,
        "sourcesUsed": sources,
    }
    # Never downgrade a richer cached entry (with proventos) with a lightweight ranking fetch
    should_write = True
    if not include_proventos and not force_refresh and existing_cached and existing_cached.get("proventosLoaded"):
        age_min = (time.time() - cache_path.stat().st_mtime) / 60.0
        if age_min < 240.0:
            should_write = False
    if should_write:
        write_json_file(cache_path, result)
    return result


async def get_batch_ranking_intel(
    root_dir: str | Path,
    items: list[dict[str, Any]],
    news_limit: int = 3,
    cvm_limit: int = 3,
    max_concurrency: int = 5,
) -> list[dict[str, Any]]:
    await get_cvm_recent_filings_index(root_dir=root_dir)
    sem = asyncio.Semaphore(max_concurrency)

    async def _fetch_one(it: dict[str, Any]) -> dict[str, Any] | None:
        async with sem:
            try:
                return await get_stock_public_intel(
                    root_dir=root_dir,
                    ticker=str(it.get("ticker") or ""),
                    company_name=str(it.get("companyName") or ""),
                    include_proventos=False,
                    news_limit=news_limit,
                    cvm_limit=cvm_limit,
                )
            except ValueError:
                return None

    results = await asyncio.gather(*[_fetch_one(it) for it in items])
    return [r for r in results if isinstance(r, dict)]


def format_public_intel_for_prompt(intel: dict[str, Any] | None, compact: bool = False) -> str:
    if not isinstance(intel, dict):
        return ""
    tk = str(intel.get("ticker") or "")
    cvm_arr = list(intel.get("cvmFilings") or [])
    news_arr = list(intel.get("news") or [])
    prov_arr = list(intel.get("proventos") or [])
    fin = intel.get("financials")

    if compact:
        segs: list[str] = []
        if cvm_arr:
            c_items = []
            for c in cvm_arr[:2]:
                subj = str(c.get("subject") or "")
                if len(subj) > 55:
                    subj = subj[:52] + "..."
                c_items.append(f"{c.get('date', '')} {c.get('category', '')}: {subj}")
            segs.append("CVM [" + "; ".join(c_items) + "]")
        if news_arr:
            n_items = []
            for n in news_arr[:2]:
                t = str(n.get("title") or "")
                if len(t) > 62:
                    t = t[:59] + "..."
                src = f"({n['source']}) " if n.get("source") else ""
                n_items.append(f"{n.get('date', '')} {src}{t}")
            segs.append("Notícias [" + "; ".join(n_items) + "]")
        if not segs:
            return ""
        line = f"{tk}: " + " | ".join(segs)
        if len(line) > 310:
            line = line[:307] + "..."
        return line

    lines: list[str] = []
    if isinstance(fin, dict):
        ult_bal = str(fin.get("ultimoBalanco") or "N/A")
        lines.append(
            f"Balanço Recente (Fundamentus): Últ. balanço {ult_bal} | "
            f"Rec. 3M {format_pt_compact_money(fin.get('receitaLiquida3m'))} "
            f"(12M {format_pt_compact_money(fin.get('receitaLiquida12m'))}) | "
            f"EBIT 3M {format_pt_compact_money(fin.get('ebit3m'))} "
            f"(12M {format_pt_compact_money(fin.get('ebit12m'))}) | "
            f"Lucro 3M {format_pt_compact_money(fin.get('lucroLiquido3m'))} "
            f"(12M {format_pt_compact_money(fin.get('lucroLiquido12m'))}) | "
            f"Dív. Bruta {format_pt_compact_money(fin.get('dividaBruta'))} | "
            f"Caixa {format_pt_compact_money(fin.get('disponibilidades'))} | "
            f"Dív. Líq. {format_pt_compact_money(fin.get('dividaLiquida'))}"
        )
    if prov_arr:
        lines.append("Últimos Proventos Anunciados (Fundamentus):")
        for p in prov_arr[:5]:
            if p.get("valor") is not None:
                v_str = f"R$ {format_pt_num(p['valor'], 4)}"
            else:
                v_str = f"R$ {p.get('valorRaw', '')}"
            lines.append(
                f"- Data-com {p.get('dataCom', '')} | {p.get('tipo', '')} | {v_str} | Pgto: {p.get('dataPagamento', '')}"
            )
    if cvm_arr:
        lines.append("Documentos Oficiais Recentes (CVM):")
        for c in cvm_arr[:6]:
            lines.append(f"- {c.get('date', '')} [{c.get('category', '')}] {c.get('subject', '')}")
    if news_arr:
        lines.append("Notícias Recentes (Google News):")
        for n in news_arr[:6]:
            src = f" ({n['source']})" if n.get("source") else ""
            lines.append(f"- {n.get('date', '')}{src}: {n.get('title', '')}")
    return "\n".join(lines)
