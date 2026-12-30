from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from backend.storage import ensure_directory


def parse_pt_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        d = float(value)
        if math.isnan(d) or math.isinf(d):
            return None
        return d

    s = str(value).strip()
    if not s or s == "-" or s.upper() == "N/A":
        return None
    s = re.sub(r"R\$", "", s, flags=re.IGNORECASE)
    s = s.replace("%", "")
    s = re.sub(r"\s+", "", s)
    if not s:
        return None

    # pt-BR: 1.234,56 -> 1234.56 ou 1.941.400.000 -> 1941400000 (nao confundir 0.001 com milhar)
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.match(r"^-?[1-9]\d{0,2}(\.\d{3})+$", s):
        s = s.replace(".", "")

    try:
        out = float(s)
        if math.isnan(out) or math.isinf(out):
            return None
        return out
    except ValueError:
        return None


def format_pt_num(value: Any, decimals: int = 2) -> str:
    n = parse_pt_number(value)
    if n is None:
        return "N/A"
    rounded = round(n, decimals)
    if decimals == 0:
        formatted = f"{int(round(rounded)):,}"
        return formatted.replace(",", ".")
    formatted = f"{rounded:,.{decimals}f}"
    # Swap US separators to pt-BR
    return formatted.replace(",", "_").replace(".", ",").replace("_", ".")


def format_pt_compact_money(value: Any) -> str:
    n = parse_pt_number(value)
    if n is None:
        return "N/A"
    abs_n = abs(n)
    if abs_n >= 1e9:
        return f"R$ {format_pt_num(n / 1e9, 2)} bi"
    if abs_n >= 1e6:
        return f"R$ {format_pt_num(n / 1e6, 2)} mi"
    return f"R$ {format_pt_num(n, 2)}"


def get_segment_info(sector: str = "", subsector: str = "", segment: str = "") -> dict[str, Any]:
    all_txt = f"{sector or ''} {subsector or ''} {segment or ''}".lower()
    label = "Outros"
    color = "slate"
    is_besst = False

    if re.search(r"segur|previd|ressegur", all_txt):
        label, color, is_besst = "Seguradora", "blue", True
    elif re.search(r"itaúsa|itausa", all_txt):
        label, color = "Holding", "indigo"
    elif re.search(r"incorpor|constru|imobili|shopping|real estate", all_txt):
        label, color = "Construção/Imóveis", "yellow"
    elif re.search(r"petróle|petrole|gás|biocomb|energy minerals", all_txt):
        label, color = "Petrolífera/Biocomb.", "orange"
    elif re.search(r"minera|siderurg|metalurg|non-energy minerals", all_txt):
        label, color = "Mineração/Sider.", "zinc"
    elif re.search(r"banco|intermediários financeiros", all_txt):
        label, color, is_besst = "Bancos", "blue", True
    elif re.search(r"holding", all_txt):
        label, color = "Holding", "indigo"
    elif re.search(r"finance|financeiro", all_txt):
        if re.search(r"bolsa|serviços financeiros diversos|mercado de capitais", all_txt):
            label, color = "Serv. Financeiros", "cyan"
        else:
            label, color, is_besst = "Bancos", "blue", True
    elif re.search(r"água|saneamento", all_txt):
        label, color, is_besst = "Saneamento", "teal", True
    elif re.search(r"energ|elétric|eletric|utilities", all_txt):
        label, color, is_besst = "Energia Elétrica", "amber", True
    elif re.search(r"telecom|communications", all_txt):
        label, color, is_besst = "Telecomunicações", "violet", True
    elif re.search(r"papel|celulose|madeira|process industries", all_txt):
        label, color = "Papel e Indústria", "emerald"
    elif re.search(r"varej|comércio|retail|consumer", all_txt):
        label, color = "Varejo/Consumo", "pink"
    elif re.search(r"saúde|medic|hospital|farm|health", all_txt):
        label, color = "Saúde", "rose"
    elif re.search(r"agro|alimento|bebida|açúcar|carnes", all_txt):
        label, color = "Agro/Alimentos", "lime"
    elif re.search(r"programas|computadores|tecnologia|software|technology", all_txt):
        label, color = "Tecnologia", "sky"
    elif re.search(
        r"máquinas|motores|equipamento|transporte|rodovia|ferrovia|aéreo|logística|producer manufacturing|transportation|commercial services",
        all_txt,
    ):
        label, color = "Bens Ind./Logística", "cyan"
    elif subsector and subsector.strip():
        label = subsector.strip()
        if len(label) > 22:
            label = label[:20] + "..."
    elif sector and sector.strip():
        label = sector.strip()

    return {"label": label, "color": color, "isBesst": is_besst}


def compute_default_stock_valuations(
    stock: dict[str, Any],
    bazin_rate: float = 6.0,
    graham_coef: float = 22.5,
    lynch_growth: float = 3.0,
    dcf_growth: float = 6.0,
    dcf_discount: float = 14.5,
    dcf_perp: float = 2.5,
) -> dict[str, float | None]:
    price = float(parse_pt_number(stock.get("price")) or 0.0)
    dy = float(parse_pt_number(stock.get("dy")) or 0.0)
    pl = float(parse_pt_number(stock.get("pl")) or 0.0)
    lpa = float(parse_pt_number(stock.get("lpa")) or 0.0)
    vpa = float(parse_pt_number(stock.get("vpa")) or 0.0)
    dpa_raw = parse_pt_number(stock.get("dpa12m"))
    dpa = float(dpa_raw) if (dpa_raw is not None and dpa_raw > 0) else (price * (dy / 100.0))

    bazin_price: float | None = None
    if bazin_rate > 0 and dpa > 0:
        bazin_price = round(dpa / (bazin_rate / 100.0), 2)
    bazin_margin = (
        round(((bazin_price - price) / price) * 100.0, 2)
        if (bazin_price is not None and price > 0)
        else None
    )

    graham_price: float | None = None
    if lpa > 0 and vpa > 0 and graham_coef > 0:
        graham_price = round(math.sqrt(graham_coef * lpa * vpa), 2)
    graham_margin = (
        round(((graham_price - price) / price) * 100.0, 2)
        if (graham_price is not None and price > 0)
        else None
    )

    lynch_ratio: float | None = None
    if pl > 0 and (dy + lynch_growth) > 0:
        lynch_ratio = round((dy + lynch_growth) / pl, 2)

    dcf_price: float | None = None
    dcf_upside: float | None = None
    fcl_raw = parse_pt_number(stock.get("fclPerShare"))
    if fcl_raw is not None and fcl_raw > 0:
        fcl = float(fcl_raw)
    elif lpa > 0:
        fcl = lpa * 0.85
    else:
        fcl = 0.0

    g = dcf_growth / 100.0
    r = dcf_discount / 100.0
    gp = dcf_perp / 100.0
    if fcl > 0 and r > 0 and r > gp:
        pv = 0.0
        cf = fcl
        for yr in range(1, 6):
            cf *= 1.0 + g
            pv += cf / math.pow(1.0 + r, yr)
        tv = (cf * (1.0 + gp)) / (r - gp)
        pv_tv = tv / math.pow(1.0 + r, 5)
        dcf_price = round(pv + pv_tv, 2)
        if price > 0:
            dcf_upside = round(((dcf_price - price) / price) * 100.0, 2)

    return {
        "bazinPrice": bazin_price,
        "bazinMargin": bazin_margin,
        "grahamPrice": graham_price,
        "grahamMargin": graham_margin,
        "lynchRatio": lynch_ratio,
        "dcfPrice": dcf_price,
        "dcfUpside": dcf_upside,
    }


def get_quant_ai_assessment(
    stock: dict[str, Any],
    selic: float = 13.75,
    valuations: dict[str, Any] | None = None,
) -> dict[str, Any]:
    score = 50
    strengths: list[str] = []
    risks: list[str] = []

    dy = parse_pt_number(stock.get("dy"))
    pl = parse_pt_number(stock.get("pl"))
    roe = parse_pt_number(stock.get("roe"))
    margem = parse_pt_number(stock.get("margemLiquida"))
    dl_ebitda = parse_pt_number(stock.get("dlEbitda"))
    cagr_rec = parse_pt_number(stock.get("receitasCagr5"))
    if cagr_rec is None:
        cagr_rec = parse_pt_number(stock.get("lucrosCagr5"))
    liq = parse_pt_number(stock.get("liquidez"))

    if dy is not None:
        if dy >= 10:
            score += 14
            strengths.append(f"Dividend Yield elevado ({format_pt_num(dy)}%)")
        elif dy >= 6:
            score += 9
            strengths.append(f"Dividend Yield acima da regra de Bazin ({format_pt_num(dy)}%)")
        elif dy < 3:
            score -= 6
            risks.append(f"Dividend Yield baixo ({format_pt_num(dy)}%)")

    if pl is not None:
        if 0 < pl <= 8:
            score += 12
            strengths.append(f"P/L descontado ({format_pt_num(pl)}x)")
        elif 8 < pl <= 15:
            score += 6
        elif pl > 25:
            score -= 10
            risks.append(f"P/L esticado ({format_pt_num(pl)}x)")
        elif pl <= 0:
            score -= 20
            risks.append("Prejuízo nos últimos 12 meses (P/L negativo)")

    if roe is not None:
        if roe >= 20:
            score += 12
            strengths.append(f"ROE elevado ({format_pt_num(roe)}%)")
        elif roe >= 12:
            score += 6
        elif roe < 5:
            score -= 10
            risks.append(f"ROE baixo ({format_pt_num(roe)}%)")

    if margem is not None:
        if margem >= 20:
            score += 7
            strengths.append(f"Margem líquida robusta ({format_pt_num(margem)}%)")
        elif 0 <= margem < 5:
            score -= 6
            risks.append(f"Margem líquida apertada ({format_pt_num(margem)}%)")
        elif margem < 0:
            score -= 15
            risks.append("Margem líquida negativa")

    if dl_ebitda is not None:
        if dl_ebitda <= 0:
            score += 8
            strengths.append(f"Caixa líquido positivo (DL/EBITDA {format_pt_num(dl_ebitda)}x)")
        elif dl_ebitda <= 2.5:
            score += 4
        elif dl_ebitda > 3.8:
            score -= 12
            risks.append(f"Alavancagem alta (DL/EBITDA {format_pt_num(dl_ebitda)}x)")

    if cagr_rec is not None:
        if cagr_rec >= 10:
            score += 6
            strengths.append(f"CAGR Receita 5A sólido ({format_pt_num(cagr_rec)}%)")
        elif cagr_rec < -5:
            score -= 8
            risks.append(f"Queda de receita em 5A (CAGR Receita 5A: {format_pt_num(cagr_rec)}%)")

    if liq is not None and liq < 500000:
        score -= 10
        risks.append("Baixa liquidez diária")

    if dy is not None and dy > 14 and cagr_rec is not None and cagr_rec < 0:
        score -= 5
        risks.append("Alerta Value Trap: DY muito alto com receita em queda em 5A")

    seg = str(stock.get("segmentoLabel") or "")
    risk_premium = 1.75
    suggested_growth = 5.5
    if seg in {"Energia Elétrica", "Saneamento", "Seguradora", "Telecomunicações"}:
        risk_premium, suggested_growth = 0.75, 5.0
    elif seg in {"Bancos", "Holding", "Serv. Financeiros"}:
        risk_premium, suggested_growth = 1.0, 6.0
    elif seg in {"Petrolífera/Biocomb.", "Mineração/Sider.", "Papel e Indústria", "Papel e Celulose"}:
        risk_premium, suggested_growth = 2.5, 3.5
    elif seg in {"Varejo", "Varejo/Consumo", "Construção/Imóveis"}:
        risk_premium, suggested_growth = 2.75, 6.5

    if cagr_rec is not None and cagr_rec > 0:
        suggested_growth = min(12.0, max(3.0, (suggested_growth + cagr_rec) / 2.0))
    suggested_discount = min(18.5, max(11.0, selic + risk_premium))

    score = max(0, min(100, int(round(score))))

    consensus_count = 0
    price = float(parse_pt_number(stock.get("price")) or 0.0)
    if valuations and price > 0:
        bp = parse_pt_number(valuations.get("bazinPrice"))
        gp = parse_pt_number(valuations.get("grahamPrice"))
        dp = parse_pt_number(valuations.get("dcfPrice"))
        lr = parse_pt_number(valuations.get("lynchRatio"))
        if bp is not None and bp > price:
            consensus_count += 1
        if gp is not None and gp > price:
            consensus_count += 1
        if dp is not None and dp > price:
            consensus_count += 1
        if lr is not None and lr >= 1.5:
            consensus_count += 1

    if score >= 80:
        verdict = "Excelente Assimetria"
    elif score >= 65:
        verdict = "Atrativa"
    elif score >= 50:
        verdict = "Neutra / Monitorar"
    else:
        verdict = "Cautela / Evitar"

    return {
        "score": score,
        "verdict": verdict,
        "consensusCount": consensus_count,
        "strengths": strengths,
        "risks": risks,
        "suggestedGrowth": round(suggested_growth, 2),
        "suggestedDiscount": round(suggested_discount, 2),
        "suggestedPerp": 2.5,
    }


def _csv_safe_text(val: Any) -> str:
    txt = str(val or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").replace(";", ",").strip()
    if txt and txt[0] in ("=", "+", "-", "@", "|"):
        txt = "'" + txt
    return txt


def build_ranking_csv_bytes(
    stocks: list[dict[str, Any]],
    selic: float = 13.75,
) -> bytes:
    def _fmt(v: Any) -> str:
        if v is None:
            return ""
        return str(v).replace(".", ",")

    rows: list[dict[str, Any]] = []
    for s in stocks:
        val = compute_default_stock_valuations(s)
        q = get_quant_ai_assessment(s, selic=selic, valuations=val)
        upsides = [u for u in (val.get("bazinMargin"), val.get("grahamMargin"), val.get("dcfUpside")) if u is not None]
        avg_upside = (sum(upsides) / len(upsides)) if upsides else -25.0
        lynch_r = val.get("lynchRatio")
        lynch_bonus = min(30.0, float(lynch_r) * 10.0) if (lynch_r is not None and lynch_r > 0) else 0.0
        composite = q["score"] * 0.65 + avg_upside * 0.45 + lynch_bonus + q["consensusCount"] * 6
        rows.append({"stock": s, "val": val, "score": q["score"], "composite": composite})

    rows.sort(key=lambda r: (r["composite"], r["score"]), reverse=True)

    lines = [
        "Rank;Ticker;Empresa;Cotacao;Segmento;DY_Pct;PL;Margem_Liquida_Pct;ROE_Pct;DL_EBITDA;Valuation_Bazin;Valuation_Graham;Valuation_Peter_Lynch;Valuation_DCF;Score_IA"
    ]
    for rank, item in enumerate(rows, start=1):
        s = item["stock"]
        v = item["val"]
        emp = _csv_safe_text(s.get("companyName"))
        seg = _csv_safe_text(s.get("segmentoLabel"))
        line = ";".join(
            [
                str(rank),
                _csv_safe_text(s.get("ticker")),
                emp,
                _fmt(s.get("price")),
                seg,
                _fmt(s.get("dy")),
                _fmt(s.get("pl")),
                _fmt(s.get("margemLiquida")),
                _fmt(s.get("roe")),
                _fmt(s.get("dlEbitda")),
                _fmt(v.get("bazinPrice")),
                _fmt(v.get("grahamPrice")),
                _fmt(v.get("lynchRatio")),
                _fmt(v.get("dcfPrice")),
                str(item["score"]),
            ]
        )
        lines.append(line)

    return "\r\n".join(lines).encode("utf-8-sig")


def export_ranking_csv(
    output_path: str | Path,
    stocks: list[dict[str, Any]],
    selic: float = 13.75,
) -> Path:
    import os
    import threading

    out = Path(output_path)
    ensure_directory(out.parent)
    data = build_ranking_csv_bytes(stocks, selic=selic)
    tmp = out.with_name(f".{out.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_bytes(data)
    os.replace(tmp, out)
    return out
