from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
import uuid
import warnings
import zipfile
from datetime import date, datetime
from typing import Any

from openpyxl import load_workbook

from backend.time_utils import sanitize_portfolio_ticker
from backend.valuation import parse_pt_number

MAX_XLSX_MEMBERS = 150
MAX_XLSX_MEMBER_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_XLSX_TOTAL_BYTES = 40 * 1024 * 1024  # 40 MB
MAX_XLSX_RATIO = 100
MAX_SHEETS = 10
MAX_ROWS_PER_SHEET = 25_000
MAX_COLS = 50

KNOWN_ETFS = {
    "BOVA11", "BOVV11", "BOVB11", "BBOV11", "IVVB11", "SPXI11", "SMAL11", "SMAC11",
    "DIVO11", "NDIV11", "HASH11", "QBTC11", "ETHE11", "DEFI11", "META11", "NASD11",
    "TECK11", "GOLD11", "XFIX11", "IMAB11", "IRFM11", "IB5M11", "B5P211", "FIXA11",
    "WRLD11", "ACWI11", "BRAX11", "PIBB11", "ECOO11", "GOVE11", "FIND11", "MATB11",
    "USAL11", "USTK11", "EURP11", "ASIA11", "XINA11", "CHIP11", "GENB11", "LFTS11",
    "LFTB11", "DEBB11", "BDEF11", "IDIV11",
    "ABTC11", "GPOS11", "BITH11", "DIVD11", "AUPO11", "NTNS11", "IMBB11", "SPXR11",
    "SOLH11",
}

FIXED_INCOME_RE = re.compile(
    r"\b(CDB|LCI|LCA|TESOURO|CRI|CRA|DEBENTURE|DEBÊNTURE|POUPANCA|POUPANÇA|RDB|LIG|LCD|LETRA FINANCEIRA)\b",
    re.IGNORECASE,
)

CRYPTO_RE = re.compile(r"\b(BTC|BITCOIN|ETH|ETHEREUM|SOL|SOLANA|BNB|DOGE|USDT|USDC|XRP|ADA|DOT)\b", re.IGNORECASE)

FORMAT_LABELS = {
    "b3_negociacao": "Extrato de Negociação B3 (Compras e Vendas)",
    "b3_movimentacao": "Extrato de Movimentação B3 (Proventos, Liquidações, Tesouro e Eventos)",
    "generic": "Planilha Genérica (.xlsx / .csv)",
    "empty": "Arquivo vazio",
    "unknown": "Formato não reconhecido",
}


def _norm_header(val: Any) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    decomposed = unicodedata.normalize("NFKD", s)
    ascii_txt = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", ascii_txt.lower()).strip()


def _parse_date_iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    if not s:
        return None
    for pat, order in (
        (r"^(\d{1,2})/(\d{1,2})/(\d{4})", "dmy"),
        (r"^(\d{4})-(\d{1,2})-(\d{1,2})", "ymd"),
        (r"^(\d{1,2})-(\d{1,2})-(\d{4})", "dmy"),
    ):
        m = re.match(pat, s)
        if not m:
            continue
        if order == "dmy":
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        else:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return date(y, mo, d).strftime("%Y-%m-%d")
        except ValueError:
            return None
    return None


def _clean_ticker(raw: str, strip_fractional: bool = True) -> str:
    s = str(raw or "").strip().upper()
    if not s:
        return ""
    # B3 Movimentação format: "PETR4 - PETROLEO BRASILEIRO S.A."
    if " - " in s:
        s = s.split(" - ", 1)[0].strip()
    s = re.sub(r"\s+", " ", s).strip()
    if strip_fractional and re.match(r"^[A-Z]{4}\d{1,2}F$", s):
        s = s[:-1]
    return s


def _infer_fixed_income_fields(name_or_ticker: str) -> dict[str, Any]:
    s = str(name_or_ticker or "").strip()
    norm = _norm_header(s).upper()
    yr_m = re.search(r"\b(20\d{2})\b", norm)
    yr = yr_m.group(1) if yr_m else ""

    if "IPCA" in norm:
        indexer = "IPCA"
        rate = 6.0
        maturity = f"{yr}-05-15" if yr else ""
    elif "PREFIXADO" in norm or "PRE-FIXADO" in norm or "PRE FIXADO" in norm:
        indexer = "PREFIXADO"
        rate = 12.0
        maturity = f"{yr}-01-01" if yr else ""
    elif "SELIC" in norm:
        indexer = "SELIC"
        rate = 0.05
        maturity = f"{yr}-03-01" if yr else ""
    else:
        indexer = "CDI"
        rate = 100.0
        maturity = ""

    is_exempt = bool(re.search(r"\b(LCI|LCA|CRI|CRA|LCD|POUPANCA|POUPANÇA)\b", s, re.IGNORECASE))
    return {
        "indexer": indexer,
        "rate": rate,
        "maturityDate": maturity,
        "isTaxExempt": is_exempt,
    }


def classify_asset_class(
    ticker: str,
    raw_name: str = "",
    fii_tickers: set[str] | None = None,
    stock_tickers: set[str] | None = None,
    etf_tickers: set[str] | None = None,
    brapi_names: dict[str, str] | None = None,
) -> str:
    tk = ticker.strip().upper()
    br_name = (brapi_names or {}).get(tk, "")
    combined_raw = f"{tk} {raw_name or ''} {br_name}"
    combined_norm = _norm_header(combined_raw)
    is_b3_ticker = bool(re.match(r"^[A-Z]{4}\d{1,2}$", tk))

    if CRYPTO_RE.search(tk) and not is_b3_ticker:
        return "cripto"
    if (
        tk in KNOWN_ETFS
        or (etf_tickers and tk in etf_tickers)
        or re.search(r"\b(etf|ishares|index|fundo de indice|classe de indice)\b", combined_norm)
    ):
        return "etf"
    if (
        (fii_tickers and tk in fii_tickers)
        or re.search(
            r"\b(fii|fiagro|fi-infra|fundo imob|fdo inv imob|fundo de investimento imobiliario|imobiliario)\b",
            combined_norm,
        )
    ):
        return "fii"
    if stock_tickers and tk in stock_tickers:
        return "acao"
    if FIXED_INCOME_RE.search(tk) or (not is_b3_ticker and FIXED_INCOME_RE.search(combined_raw)):
        return "renda_fixa"
    if re.match(r"^[A-Z]{4}(32|33|34|35|39)$", tk):
        return "bdr"
    if tk.endswith("11"):
        if re.search(r"imob|log|shop|receb|rend|cri|titulo|real estate", combined_norm):
            return "fii"
        return "acao"
    return "acao"


def _make_import_hash(*parts: Any) -> str:
    raw = "|".join(str(p if p is not None else "").strip().upper() for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _detect_format_and_header(rows: list[list[Any]]) -> tuple[str, int, list[str]]:
    for idx, row in enumerate(rows[:15]):
        headers = [_norm_header(c) for c in row]
        if not any(headers):
            continue
        joined = " | ".join(headers)
        if "data do negocio" in joined and ("codigo de negociacao" in joined or "negociacao" in joined):
            return "b3_negociacao", idx, headers
        if "entrada/saida" in joined and "movimentacao" in joined and "produto" in joined:
            return "b3_movimentacao", idx, headers
        has_ticker = any(k in joined for k in ("ticker", "ativo", "codigo", "papel", "produto"))
        has_date = any(k in joined for k in ("data", "date"))
        if has_ticker and has_date:
            return "generic", idx, headers
    return "unknown", 0, [_norm_header(c) for c in rows[0]] if rows else []


def _validate_xlsx_zip_safety(file_bytes: bytes) -> None:
    try:
        zf = zipfile.ZipFile(io.BytesIO(file_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ValueError("Arquivo Excel (.xlsx) inválido, corrompido ou protegido por senha.") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_XLSX_MEMBERS:
            raise ValueError("Arquivo Excel (.xlsx) excede o limite de segurança de componentes internos.")
        total_uncompressed = 0
        total_compressed = max(1, len(file_bytes))
        for info in infos:
            name = info.filename or ""
            if "\x00" in name or "\\" in name or name.startswith("/") or ".." in name.split("/"):
                raise ValueError("Arquivo Excel (.xlsx) contém caminhos internos inválidos.")
            if info.file_size > MAX_XLSX_MEMBER_BYTES:
                raise ValueError("Componente interno do Excel (.xlsx) excede o tamanho máximo permitido.")
            member_bytes = 0
            with zf.open(info, "r") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    member_bytes += len(chunk)
                    total_uncompressed += len(chunk)
                    if member_bytes > MAX_XLSX_MEMBER_BYTES or total_uncompressed > MAX_XLSX_TOTAL_BYTES:
                        raise ValueError("Arquivo Excel (.xlsx) descomprimido excede o limite de segurança (40 MB).")
        if total_uncompressed > 2 * 1024 * 1024 and (total_uncompressed / total_compressed) > MAX_XLSX_RATIO:
            raise ValueError("Arquivo Excel (.xlsx) rejeitado por taxa de compressão anômala.")


def _load_best_sheet_rows(file_bytes: bytes, filename: str) -> tuple[list[list[Any]], str, int, list[str]]:
    ext = (filename or "").lower().rsplit(".", 1)[-1] if "." in (filename or "") else ""
    if ext == "xls":
        raise ValueError("Formato .xls antigo não suportado. Exporte a planilha como .xlsx ou .csv.")
    if ext == "xlsm":
        raise ValueError("Arquivos com macros (.xlsm) não são permitidos. Exporte como .xlsx ou .csv.")
    if ext == "xlsx":
        _validate_xlsx_zip_safety(file_bytes)
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")
                wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
        except Exception as exc:
            raise ValueError("Arquivo Excel (.xlsx) inválido, corrompido ou protegido por senha.") from exc
        try:
            active_rows: list[list[Any]] = []
            generic_candidate: tuple[list[list[Any]], str, int, list[str]] | None = None
            for ws in wb.worksheets[:MAX_SHEETS]:
                # IMPORTANT: B3 official exports often omit/corrupt <dimension ref="A1:A1"/>.
                # Calling reset_dimensions() forces streaming over all actual rows in O(1) memory.
                try:
                    ws.reset_dimensions()
                except Exception:
                    pass
                rows: list[list[Any]] = []
                for r in ws.iter_rows(values_only=True):
                    rows.append(list(r[:MAX_COLS]))
                    if len(rows) >= MAX_ROWS_PER_SHEET:
                        break
                if ws is wb.active:
                    active_rows = rows
                if not rows:
                    continue
                fmt, hdr_idx, headers = _detect_format_and_header(rows)
                if fmt in ("b3_negociacao", "b3_movimentacao"):
                    return rows, fmt, hdr_idx, headers
                if fmt == "generic" and generic_candidate is None:
                    generic_candidate = (rows, fmt, hdr_idx, headers)
            if generic_candidate is not None:
                return generic_candidate
            if not active_rows:
                return [], "empty", 0, []
            fmt, hdr_idx, headers = _detect_format_and_header(active_rows)
            return active_rows, fmt, hdr_idx, headers
        finally:
            wb.close()

    # CSV fallback: try utf-8-sig, utf-8, then latin-1
    text = ""
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            text = file_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text.strip():
        return [], "empty", 0, []
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
        delim = dialect.delimiter
    except csv.Error:
        delim = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    rows = []
    for row in reader:
        rows.append(row[:MAX_COLS])
        if len(rows) >= MAX_ROWS_PER_SHEET:
            break
    if not rows:
        return [], "empty", 0, []
    fmt, hdr_idx, headers = _detect_format_and_header(rows)
    return rows, fmt, hdr_idx, headers


def _find_col(headers: list[str], candidates: list[str]) -> int | None:
    for cand in candidates:
        for i, h in enumerate(headers):
            if h == cand:
                return i
    for cand in candidates:
        for i, h in enumerate(headers):
            if cand in h:
                return i
    return None


def _cell(row: list[Any], idx: int | None) -> Any:
    if idx is None or idx >= len(row):
        return None
    return row[idx]


def parse_b3_file(
    file_bytes: bytes,
    filename: str,
    existing_tx_hashes: set[str] | None = None,
    existing_div_hashes: set[str] | None = None,
    fii_tickers: set[str] | None = None,
    stock_tickers: set[str] | None = None,
    etf_tickers: set[str] | None = None,
    brapi_names: dict[str, str] | None = None,
    skip_liquidacao: bool = False,
) -> dict[str, Any]:
    tx_hashes = set(existing_tx_hashes or set())
    div_hashes = set(existing_div_hashes or set())

    rows, fmt, hdr_idx, headers = _load_best_sheet_rows(file_bytes, filename)
    if not rows:
        return {
            "formatDetected": "empty",
            "formatLabel": FORMAT_LABELS["empty"],
            "transactions": [],
            "dividends": [],
            "duplicatesSkipped": 0,
            "liquidacaoSkipped": 0,
            "warnings": ["Arquivo vazio ou ilegível."],
            "totalRowsRead": 0,
        }

    data_rows = rows[hdr_idx + 1 :]
    transactions: list[dict[str, Any]] = []
    dividends: list[dict[str, Any]] = []
    warnings_list: list[str] = []
    duplicates_skipped = 0
    liquidacao_skipped = 0
    total_read = 0
    file_tx_occ: dict[str, int] = {}
    file_div_occ: dict[str, int] = {}

    if fmt == "b3_negociacao":
        i_date = _find_col(headers, ["data do negocio", "data"])
        i_op = _find_col(headers, ["tipo de movimentacao", "operacao"])
        i_tk = _find_col(headers, ["codigo de negociacao", "codigo", "ticker"])
        i_inst = _find_col(headers, ["instituicao", "corretora"])
        i_qty = _find_col(headers, ["quantidade", "qtd"])
        i_price = _find_col(headers, ["preco", "preco unitario"])
        i_total = _find_col(headers, ["valor", "valor total"])

        for row in data_rows:
            if not any(c is not None and str(c).strip() for c in row):
                continue
            total_read += 1
            iso_dt = _parse_date_iso(_cell(row, i_date))
            tk = _clean_ticker(str(_cell(row, i_tk) or ""), strip_fractional=True)
            qty = parse_pt_number(_cell(row, i_qty))
            price = parse_pt_number(_cell(row, i_price))
            total = parse_pt_number(_cell(row, i_total))
            if price is None and total is not None and qty and qty > 0:
                price = round(total / qty, 6)
            op_raw = _norm_header(_cell(row, i_op))
            op = "venda" if "venda" in op_raw else "compra"
            broker = str(_cell(row, i_inst) or "").strip()

            if not iso_dt or not tk or not qty or qty <= 0 or price is None or price < 0:
                warnings_list.append(f"Linha ignorada (dados incompletos): {tk or '?'} {iso_dt or '?'}")
                continue

            base_key = f"b3_neg|{iso_dt}|{op}|{tk}|{round(qty, 6)}|{round(price, 4)}|{broker}"
            occ = file_tx_occ.get(base_key, 0)
            file_tx_occ[base_key] = occ + 1
            h = _make_import_hash(base_key, occ)
            if h in tx_hashes:
                duplicates_skipped += 1
                continue
            tx_hashes.add(h)
            asset_class = classify_asset_class(
                tk,
                fii_tickers=fii_tickers,
                stock_tickers=stock_tickers,
                etf_tickers=etf_tickers,
                brapi_names=brapi_names,
            )
            try:
                tk = sanitize_portfolio_ticker(tk, asset_class)
            except ValueError:
                warnings_list.append(f"Linha ignorada (ticker inválido): {tk[:20]} {iso_dt}")
                continue
            transactions.append(
                {
                    "id": str(uuid.uuid4()),
                    "date": iso_dt,
                    "operation": op,
                    "assetClass": asset_class,
                    "ticker": tk,
                    "name": (brapi_names or {}).get(tk) or tk,
                    "quantity": round(qty, 8),
                    "unitPrice": round(price, 6),
                    "fees": 0.0,
                    "broker": broker[:80],
                    "sector": "",
                    "notes": f"Importado B3 Negociação ({filename})"[:300],
                    "source": "b3_import",
                    "b3Origin": "b3_negociacao",
                    "importHash": h,
                }
            )

    elif fmt == "b3_movimentacao":
        i_io = _find_col(headers, ["entrada/saida"])
        i_date = _find_col(headers, ["data"])
        i_mov = _find_col(headers, ["movimentacao"])
        i_prod = _find_col(headers, ["produto"])
        i_inst = _find_col(headers, ["instituicao", "corretora"])
        i_qty = _find_col(headers, ["quantidade", "qtd"])
        i_price = _find_col(headers, ["preco unitario", "preco"])
        i_val = _find_col(headers, ["valor da operacao", "valor"])

        for row in data_rows:
            if not any(c is not None and str(c).strip() for c in row):
                continue
            total_read += 1
            iso_dt = _parse_date_iso(_cell(row, i_date))
            io_dir = _norm_header(_cell(row, i_io))
            mov_raw = str(_cell(row, i_mov) or "").strip()
            mov_norm = _norm_header(mov_raw)
            prod_raw = str(_cell(row, i_prod) or "").strip()
            tk = _clean_ticker(prod_raw, strip_fractional=True)
            broker = str(_cell(row, i_inst) or "").strip()
            qty = parse_pt_number(_cell(row, i_qty))
            price = parse_pt_number(_cell(row, i_price))
            val = parse_pt_number(_cell(row, i_val))

            if not iso_dt or not tk:
                continue

            asset_class = classify_asset_class(
                tk,
                raw_name=prod_raw,
                fii_tickers=fii_tickers,
                stock_tickers=stock_tickers,
                etf_tickers=etf_tickers,
                brapi_names=brapi_names,
            )

            # Proventos (Dividendo / JCP / Rendimento / Restituição de Capital)
            if any(k in mov_norm for k in ("dividendo", "juros sobre capital", "jcp", "rendimento", "restituicao de capital")):
                if "debito" in io_dir:
                    continue
                net_val = val if (val is not None and val > 0) else ((qty * price) if (qty and price) else None)
                if not net_val or net_val <= 0:
                    continue
                if "juros sobre capital" in mov_norm or "jcp" in mov_norm:
                    div_type = "jcp"
                elif "rendimento" in mov_norm:
                    div_type = "rendimento"
                elif "restituicao de capital" in mov_norm:
                    div_type = "restituicao"
                else:
                    div_type = "dividendo"
                base_key = f"b3_div|{iso_dt}|{div_type}|{tk}|{round(net_val, 2)}|{broker}"
                occ = file_div_occ.get(base_key, 0)
                file_div_occ[base_key] = occ + 1
                h = _make_import_hash(base_key, occ)
                if h in div_hashes:
                    duplicates_skipped += 1
                    continue
                div_hashes.add(h)
                try:
                    safe_div_tk = sanitize_portfolio_ticker(tk, asset_class)
                except ValueError:
                    warnings_list.append(f"Provento ignorado (ticker inválido): {tk[:20]} {iso_dt}")
                    continue
                dividends.append(
                    {
                        "id": str(uuid.uuid4()),
                        "payDate": iso_dt,
                        "ticker": safe_div_tk,
                        "assetClass": asset_class,
                        "type": div_type,
                        "quantity": round(qty, 8) if qty else None,
                        "unitValue": round(price, 6) if price else None,
                        "netValue": round(net_val, 2),
                        "source": "b3_import",
                        "importHash": h,
                    }
                )
                continue

            # Eventos societários / liquidação / Tesouro Direto
            op: str | None = None
            is_liquidacao = False
            if "bonificacao" in mov_norm:
                op = "bonificacao"
            elif "incorporacao" in mov_norm and "credito" in io_dir:
                op = "bonificacao"
            elif "fracao em ativos" in mov_norm and "debito" in io_dir:
                op = "fracao"
            elif "desdobro" in mov_norm or "desdobramento" in mov_norm:
                # B3 Movimentação reports credited delta share count (not multiplier factor).
                # Recording as zero-cost bonificacao preserves exact quantity and adjusts avg price.
                if "debito" in io_dir:
                    continue
                op = "bonificacao"
            elif "grupamento" in mov_norm:
                warnings_list.append(
                    f"Grupamento detectado em {tk} ({iso_dt}): ajuste manualmente o fator de grupamento para evitar distorção de quantidade."
                )
                continue
            elif "liquidacao" in mov_norm:
                is_liquidacao = True
                if "credito" in io_dir:
                    op = "compra"
                elif "debito" in io_dir:
                    op = "venda"
            elif "compra" in mov_norm:
                op = "compra"
            elif "venda" in mov_norm or "resgate" in mov_norm:
                op = "venda"

            if not op or not qty or qty <= 0:
                continue

            if is_liquidacao and skip_liquidacao:
                liquidacao_skipped += 1
                continue

            if "desdobro" in mov_norm or "desdobramento" in mov_norm:
                unit_p = 0.0
            else:
                unit_p = price if (price is not None and price > 0) else ((val / qty) if (val and qty > 0) else 0.0)
            if op in ("compra", "venda") and unit_p <= 0:
                continue

            base_key = f"b3_mov|{iso_dt}|{op}|{tk}|{round(qty, 6)}|{round(unit_p, 4)}|{broker}"
            occ = file_tx_occ.get(base_key, 0)
            file_tx_occ[base_key] = occ + 1
            h = _make_import_hash(base_key, occ)
            if h in tx_hashes:
                duplicates_skipped += 1
                continue
            tx_hashes.add(h)
            note = (
                f"Importado B3 Mov. (Incorporação: {mov_raw})"
                if "incorporacao" in mov_norm
                else f"Importado B3 Mov. ({mov_raw})"
            )
            try:
                safe_tx_tk = sanitize_portfolio_ticker(tk, asset_class)
            except ValueError:
                warnings_list.append(f"Linha ignorada (ticker inválido): {tk[:20]} {iso_dt}")
                continue
            tx: dict[str, Any] = {
                "id": str(uuid.uuid4()),
                "date": iso_dt,
                "operation": op,
                "assetClass": asset_class,
                "ticker": safe_tx_tk,
                "name": prod_raw[:120],
                "quantity": round(qty, 8),
                "unitPrice": round(unit_p, 6),
                "fees": 0.0,
                "broker": broker[:80],
                "sector": "",
                "notes": note[:300],
                "source": "b3_import",
                "b3Origin": "b3_movimentacao",
                "importHash": h,
            }
            if asset_class == "renda_fixa":
                tx.update(_infer_fixed_income_fields(prod_raw or tk))
            transactions.append(tx)

    elif fmt == "generic":
        i_date = _find_col(headers, ["data", "date", "data operacao", "data do negocio"])
        i_tk = _find_col(headers, ["ticker", "codigo", "ativo", "papel", "produto"])
        i_cls = _find_col(headers, ["classe", "tipo ativo", "categoria"])
        i_op = _find_col(headers, ["operacao", "tipo", "tipo de movimentacao", "lado"])
        i_qty = _find_col(headers, ["quantidade", "qtd", "cotas"])
        i_price = _find_col(headers, ["preco", "preco unitario", "valor unitario", "pm"])
        i_fees = _find_col(headers, ["taxas", "custos", "corretagem"])
        i_inst = _find_col(headers, ["corretora", "instituicao", "banco"])
        i_idx = _find_col(headers, ["indexador"])
        i_rate = _find_col(headers, ["taxa"])
        i_mat = _find_col(headers, ["vencimento"])

        for row in data_rows:
            if not any(c is not None and str(c).strip() for c in row):
                continue
            total_read += 1
            iso_dt = _parse_date_iso(_cell(row, i_date))
            tk_raw = str(_cell(row, i_tk) or "").strip()
            tk = _clean_ticker(tk_raw, strip_fractional=True)
            qty = parse_pt_number(_cell(row, i_qty))
            price = parse_pt_number(_cell(row, i_price))
            fees = parse_pt_number(_cell(row, i_fees)) or 0.0
            broker = str(_cell(row, i_inst) or "").strip()
            op_raw = _norm_header(_cell(row, i_op))
            cls_raw = _norm_header(_cell(row, i_cls))

            if not iso_dt or not tk or not qty or qty <= 0 or price is None or price < 0:
                continue

            if "venda" in op_raw or "resgate" in op_raw:
                op = "venda"
            elif "bonif" in op_raw:
                op = "bonificacao"
            else:
                op = "compra"

            if "fii" in cls_raw or "imob" in cls_raw:
                asset_class = "fii"
            elif "etf" in cls_raw:
                asset_class = "etf"
            elif "bdr" in cls_raw:
                asset_class = "bdr"
            elif "renda fixa" in cls_raw or "tesouro" in cls_raw or "cdb" in cls_raw:
                asset_class = "renda_fixa"
            elif "cripto" in cls_raw or "crypto" in cls_raw:
                asset_class = "cripto"
            elif "acao" in cls_raw or "acoes" in cls_raw:
                asset_class = "acao"
            else:
                asset_class = classify_asset_class(
                    tk,
                    raw_name=tk_raw,
                    fii_tickers=fii_tickers,
                    stock_tickers=stock_tickers,
                    etf_tickers=etf_tickers,
                    brapi_names=brapi_names,
                )

            base_key = f"gen|{iso_dt}|{op}|{asset_class}|{tk}|{round(qty, 6)}|{round(price, 4)}|{broker}"
            occ = file_tx_occ.get(base_key, 0)
            file_tx_occ[base_key] = occ + 1
            h = _make_import_hash(base_key, occ)
            if h in tx_hashes:
                duplicates_skipped += 1
                continue
            tx_hashes.add(h)
            tx: dict[str, Any] = {
                "id": str(uuid.uuid4()),
                "date": iso_dt,
                "operation": op,
                "assetClass": asset_class,
                "ticker": tk,
                "name": tk_raw,
                "quantity": round(qty, 8),
                "unitPrice": round(price, 6),
                "fees": round(fees, 2),
                "broker": broker,
                "sector": "",
                "notes": f"Importado ({filename})",
                "source": "b3_import",
                "importHash": h,
            }
            if asset_class == "renda_fixa":
                inferred = _infer_fixed_income_fields(tk_raw or tk)
                tx["indexer"] = str(_cell(row, i_idx) or inferred["indexer"]).strip().upper()
                parsed_rate = parse_pt_number(_cell(row, i_rate))
                tx["rate"] = parsed_rate if parsed_rate is not None else inferred["rate"]
                tx["maturityDate"] = _parse_date_iso(_cell(row, i_mat)) or inferred["maturityDate"]
                tx["isTaxExempt"] = inferred["isTaxExempt"]
            transactions.append(tx)
    else:
        warnings_list.append(
            "Formato não reconhecido. Envie uma planilha oficial da B3 ('Negociação' ou 'Movimentação' .xlsx/.csv) ou CSV com colunas Data, Ticker, Operação, Quantidade e Preço."
        )

    return {
        "formatDetected": fmt,
        "formatLabel": FORMAT_LABELS.get(fmt, FORMAT_LABELS["unknown"]),
        "transactions": transactions,
        "dividends": dividends,
        "duplicatesSkipped": duplicates_skipped,
        "liquidacaoSkipped": liquidacao_skipped,
        "warnings": warnings_list[:25],
        "totalRowsRead": total_read,
    }
