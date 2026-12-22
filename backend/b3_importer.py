from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
import uuid
from datetime import date, datetime
from typing import Any

from openpyxl import load_workbook

from backend.valuation import parse_pt_number

KNOWN_ETFS = {
    "BOVA11", "BOVV11", "BOVB11", "BBOV11", "IVVB11", "SPXI11", "SMAL11", "SMAC11",
    "DIVO11", "NDIV11", "HASH11", "QBTC11", "ETHE11", "DEFI11", "META11", "NASD11",
    "TECK11", "GOLD11", "XFIX11", "IMAB11", "IRFM11", "IB5M11", "B5P211", "FIXA11",
    "WRLD11", "ACWI11", "BRAX11", "PIBB11", "ECOO11", "GOVE11", "FIND11", "MATB11",
    "USAL11", "USTK11", "EURP11", "ASIA11", "XINA11", "CHIP11", "GENB11", "LFTS11",
    "LFTB11", "DEBB11", "BDEF11", "IDIV11",
}

FIXED_INCOME_RE = re.compile(
    r"\b(CDB|LCI|LCA|TESOURO|CRI|CRA|DEBENTURE|DEBÊNTURE|POUPANCA|POUPANÇA|RDB|LIG|LCD|LETRA FINANCEIRA)\b",
    re.IGNORECASE,
)

CRYPTO_RE = re.compile(r"\b(BTC|BITCOIN|ETH|ETHEREUM|SOL|SOLANA|USDT|USDC|XRP|ADA|DOT)\b", re.IGNORECASE)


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
    m = re.match(r"^(\d{2})/(\d{2})/(\d{4})", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m2 = re.match(r"^(\d{4})-(\d{2})-(\d{2})", s)
    if m2:
        return f"{m2.group(1)}-{m2.group(2)}-{m2.group(3)}"
    m3 = re.match(r"^(\d{2})-(\d{2})-(\d{4})", s)
    if m3:
        return f"{m3.group(3)}-{m3.group(2)}-{m3.group(1)}"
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


def classify_asset_class(
    ticker: str,
    raw_name: str = "",
    fii_tickers: set[str] | None = None,
    stock_tickers: set[str] | None = None,
) -> str:
    tk = ticker.strip().upper()
    combined = f"{tk} {raw_name or ''}".upper()
    if FIXED_INCOME_RE.search(combined):
        return "renda_fixa"
    if CRYPTO_RE.search(tk) and not re.match(r"^[A-Z]{4}\d{1,2}$", tk):
        return "cripto"
    if tk in KNOWN_ETFS or "ETF" in combined or "ISHARES" in combined or "INDEX" in combined:
        return "etf"
    if fii_tickers and tk in fii_tickers:
        return "fii"
    if stock_tickers and tk in stock_tickers:
        return "acao"
    if re.search(r"\b(FII|FIAGRO|FI-INFRA|FUNDO IMOB|FDO INV IMOB)\b", combined):
        return "fii"
    if re.match(r"^[A-Z]{4}(32|33|34|35|39)$", tk):
        return "bdr"
    if tk.endswith("11"):
        # Default *11 unknown ticker with FII cues -> fii, otherwise acao (Units)
        if re.search(r"IMOB|LOG|SHOP|RECEB|REND|CRI|TITULO", combined):
            return "fii"
        return "acao"
    return "acao"


def _make_import_hash(*parts: Any) -> str:
    raw = "|".join(str(p if p is not None else "").strip().upper() for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _load_rows_from_bytes(file_bytes: bytes, filename: str) -> list[list[Any]]:
    ext = (filename or "").lower().rsplit(".", 1)[-1] if "." in (filename or "") else ""
    if ext in ("xlsx", "xlsm"):
        wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
        ws = wb.active
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
        return rows

    # CSV fallback: try utf-8-sig then latin-1
    text = ""
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            text = file_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text.strip():
        return []
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
        delim = dialect.delimiter
    except csv.Error:
        delim = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delim)
    return [row for row in reader]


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
) -> dict[str, Any]:
    tx_hashes = set(existing_tx_hashes or set())
    div_hashes = set(existing_div_hashes or set())

    rows = _load_rows_from_bytes(file_bytes, filename)
    if not rows:
        return {
            "formatDetected": "empty",
            "transactions": [],
            "dividends": [],
            "duplicatesSkipped": 0,
            "warnings": ["Arquivo vazio ou ilegível."],
            "totalRowsRead": 0,
        }

    fmt, hdr_idx, headers = _detect_format_and_header(rows)
    data_rows = rows[hdr_idx + 1 :]
    transactions: list[dict[str, Any]] = []
    dividends: list[dict[str, Any]] = []
    warnings: list[str] = []
    duplicates_skipped = 0
    total_read = 0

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
                warnings.append(f"Linha ignorada (dados incompletos): {tk or '?'} {iso_dt or '?'}")
                continue

            h = _make_import_hash("b3_neg", iso_dt, op, tk, round(qty, 6), round(price, 4), broker)
            if h in tx_hashes:
                duplicates_skipped += 1
                continue
            tx_hashes.add(h)
            asset_class = classify_asset_class(tk, fii_tickers=fii_tickers, stock_tickers=stock_tickers)
            transactions.append(
                {
                    "id": str(uuid.uuid4()),
                    "date": iso_dt,
                    "operation": op,
                    "assetClass": asset_class,
                    "ticker": tk,
                    "name": tk,
                    "quantity": round(qty, 8),
                    "unitPrice": round(price, 6),
                    "fees": 0.0,
                    "broker": broker,
                    "sector": "",
                    "notes": f"Importado B3 ({filename})",
                    "source": "b3_import",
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

            asset_class = classify_asset_class(tk, raw_name=prod_raw, fii_tickers=fii_tickers, stock_tickers=stock_tickers)

            # Proventos (Dividendo / JCP / Rendimento)
            if any(k in mov_norm for k in ("dividendo", "juros sobre capital", "jcp", "rendimento")):
                net_val = val if (val is not None and val > 0) else ((qty * price) if (qty and price) else None)
                if not net_val or net_val <= 0:
                    continue
                if "juros sobre capital" in mov_norm or "jcp" in mov_norm:
                    div_type = "jcp"
                elif "rendimento" in mov_norm:
                    div_type = "rendimento"
                else:
                    div_type = "dividendo"
                h = _make_import_hash("b3_div", iso_dt, div_type, tk, round(net_val, 2), broker)
                if h in div_hashes:
                    duplicates_skipped += 1
                    continue
                div_hashes.add(h)
                dividends.append(
                    {
                        "id": str(uuid.uuid4()),
                        "payDate": iso_dt,
                        "ticker": tk,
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

            # Eventos societários / liquidação
            op: str | None = None
            if "bonificacao" in mov_norm:
                op = "bonificacao"
            elif "desdobro" in mov_norm or "desdobramento" in mov_norm:
                op = "desdobramento"
            elif "grupamento" in mov_norm:
                op = "grupamento"
            elif "compra" in mov_norm or ("liquidacao" in mov_norm and "credito" in io_dir):
                op = "compra"
            elif "venda" in mov_norm or ("liquidacao" in mov_norm and "debito" in io_dir):
                op = "venda"

            if not op or not qty or qty <= 0:
                continue
            unit_p = price if (price is not None and price >= 0) else ((val / qty) if (val and qty > 0) else 0.0)
            if op in ("compra", "venda") and unit_p <= 0:
                continue

            h = _make_import_hash("b3_mov", iso_dt, op, tk, round(qty, 6), round(unit_p, 4), broker)
            if h in tx_hashes:
                duplicates_skipped += 1
                continue
            tx_hashes.add(h)
            transactions.append(
                {
                    "id": str(uuid.uuid4()),
                    "date": iso_dt,
                    "operation": op,
                    "assetClass": asset_class,
                    "ticker": tk,
                    "name": prod_raw,
                    "quantity": round(qty, 8),
                    "unitPrice": round(unit_p, 6),
                    "fees": 0.0,
                    "broker": broker,
                    "sector": "",
                    "notes": f"Importado B3 Mov. ({mov_raw})",
                    "source": "b3_import",
                    "importHash": h,
                }
            )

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
                asset_class = classify_asset_class(tk, raw_name=tk_raw, fii_tickers=fii_tickers, stock_tickers=stock_tickers)

            h = _make_import_hash("gen", iso_dt, op, asset_class, tk, round(qty, 6), round(price, 4), broker)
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
                tx["indexer"] = str(_cell(row, i_idx) or "CDI").strip().upper()
                tx["rate"] = parse_pt_number(_cell(row, i_rate)) or 100.0
                tx["maturityDate"] = _parse_date_iso(_cell(row, i_mat)) or ""
                tx["isTaxExempt"] = bool(re.search(r"\b(LCI|LCA|CRI|CRA|LCD|POUPANCA)\b", tk, re.IGNORECASE))
            transactions.append(tx)
    else:
        warnings.append(
            "Formato não reconhecido. Envie uma planilha oficial da B3 ('Negociação' ou 'Movimentação' .xlsx/.csv) ou CSV com colunas Data, Ticker, Operação, Quantidade e Preço."
        )

    return {
        "formatDetected": fmt,
        "transactions": transactions,
        "dividends": dividends,
        "duplicatesSkipped": duplicates_skipped,
        "warnings": warnings[:25],
        "totalRowsRead": total_read,
    }
